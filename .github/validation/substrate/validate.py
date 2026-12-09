# SPDX-License-Identifier: Apache-2.0
"""Run released OpenShell qualification inside real Substrate microVM Actors."""

import json
from pathlib import Path
import subprocess
import time
from urllib.request import Request, build_opener, ProxyHandler
import uuid

EVIDENCE = Path('evidence')
NAMESPACE = 'openshell-validation'
SEQUENCE = 0


def command(*args, json_output=False, timeout=300):
    global SEQUENCE
    SEQUENCE += 1
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    (EVIDENCE / f'command-{SEQUENCE:03}.json').write_text(json.dumps({
        'argv': args, 'returncode': result.returncode,
        'stdout': result.stdout, 'stderr': result.stderr,
    }, indent=2))
    if result.returncode:
        raise RuntimeError(f'{args}: {result.stderr[-4000:]}')
    return json.loads(result.stdout) if json_output else result.stdout


def ate(*args):
    return command('kubectl-ate', *args, '-a', NAMESPACE, '-o', 'json', json_output=True)


def actor_get(name):
    result = ate('get', 'actor', name)
    return result['actors'][0] if 'actors' in result else result


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def http(path, marker=None):
    data = None if marker is None else json.dumps({'marker': marker}).encode()
    request = Request('http://127.0.0.1:18080' + path, data=data,
                      headers={'Content-Type': 'application/json'})
    with build_opener(ProxyHandler({})).open(request, timeout=90) as response:
        return json.load(response)


def start_proxy(name):
    log = open(EVIDENCE / f'proxy-{name}.log', 'w')
    process = subprocess.Popen(
        ['kubectl-ate', 'proxy', 'actor', name, '18080:8080', '-a', NAMESPACE],
        stdout=log, stderr=log,
    )
    try:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('actor proxy exited')
            try:
                http('/state')
                return process, log
            except OSError:
                time.sleep(1)
        raise TimeoutError('actor proxy did not become ready')
    except BaseException:
        stop_proxy(process, log)
        raise


def stop_proxy(process, log):
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    log.close()


def qualify(label):
    result = http('/qualify')
    (EVIDENCE / f'qualification-{label}.json').write_text(json.dumps(result, indent=2))
    require(result['exit_code'] == 0, f'OpenShell qualification failed: {result}')
    report = json.loads(result['stdout'])
    require(report.get('qualified') is True, f'qualification incomplete: {report}')
    return report


def deploy():
    pool = {
        'apiVersion': 'ate.dev/v1', 'kind': 'WorkerPool',
        'metadata': {'name': 'validation', 'namespace': NAMESPACE,
                     'labels': {'workload': 'openshell-validation'}},
        'spec': {
            'replicas': 1,
            'sandboxClasses': [{'name': 'microvm', 'configRef': {'name': 'microvm'}}],
            'workerImage': 'ghcr.io/agent-substrate/substrate/ateworker-microvm:v1.0.1',
            'template': {'resources': {'limits': {'cpu': '1', 'memory': '1Gi'},
                                       'requests': {'cpu': '250m', 'memory': '1Gi'}}},
        },
    }
    command('kubectl', 'create', 'namespace', NAMESPACE)
    path = EVIDENCE / 'pool.json'
    path.write_text(json.dumps(pool, indent=2))
    command('kubectl', 'apply', '-f', str(path))
    command('kubectl-ate', 'create', 'atespace', NAMESPACE)
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        pods = command('kubectl', 'get', 'pods', '-n', NAMESPACE, '-o', 'json', json_output=True)
        if any(c.get('type') == 'Ready' and c.get('status') == 'True'
               for pod in pods.get('items', []) for c in pod.get('status', {}).get('conditions', [])):
            return
        time.sleep(3)
    raise TimeoutError('microVM worker did not become ready')


def run_case(fidelity):
    name = fidelity.lower()
    image = json.loads((EVIDENCE / 'workload-image.json').read_text())[0]
    require('@sha256:' in image, 'test image must be digest-pinned')
    template = {
        'metadata': {'atespace': NAMESPACE, 'name': name},
        'workerSelector': {'matchLabels': {'workload': 'openshell-validation'}},
        'containers': [{
            'name': 'probe', 'image': image,
            'wakeupProbe': {'httpGet': {'path': '/state', 'port': 8080}, 'timeoutSeconds': 120},
            'securityContext': {'capabilities': {'drop': ['ALL'], 'add': ['SETPCAP', 'SETUID', 'SETGID']}},
        }],
        'resources': {'limits': {'cpuMillicores': 1000, 'memoryBytes': 536870912}},
        'snapshotConfig': {'preferredFidelity': 'SNAPSHOT_FIDELITY_' + fidelity,
                           'goldenSnapshotConfig': {'mode': 'GOLDEN_SNAPSHOT_MODE_DISABLED'}},
    }
    path = EVIDENCE / f'template-{name}.json'
    path.write_text(json.dumps(template, indent=2))
    command('kubectl-ate', 'create', 'actor-template', '-f', str(path), '-o', 'json', json_output=True)
    created = ate('create', 'actor', name, '--template', name)
    ate('resume', 'actor', name)
    process, log = start_proxy(name)
    results = {'fidelity': fidelity, 'actor_uid': created['metadata']['uid'], 'cycles': []}
    try:
        results['fresh_qualification'] = qualify(name + '-fresh')
        marker = str(uuid.uuid4())
        initial = http('/arm', marker)
        (EVIDENCE / f'armed-{name}.json').write_text(json.dumps(initial, indent=2))
        require(initial['marker'] == marker, 'arming failed')
        if fidelity == 'MEMORY':
            for i in range(3):
                before = http('/state')
                suspended = ate('suspend', 'actor', name, '--mode', 'sync')
                require(suspended['status']['state'] == 'ACTOR_STATE_SUSPENDED', 'suspend did not settle')
                # Read only control-plane state here: router requests resume Actors.
                time.sleep(2)
                require(actor_get(name)['status']['state'] == 'ACTOR_STATE_SUSPENDED', 'actor resumed without request')
                ate('resume', 'actor', name)
                after = http('/state')
                require(after['marker'] == marker and after['ticks'] >= before['ticks'], 'memory lost during resume')
                report = qualify(f'{name}-resume-{i + 1}')
                results['cycles'].append({'before': before, 'after': after, 'qualification': report})
        suspended = ate('suspend', 'actor', name, '--mode', 'sync')
        snaps = suspended['status']['snapshots']
        snap = max(snaps, key=lambda s: int(s['generation']))
        require(snap['fidelity'] == 'SNAPSHOT_FIDELITY_' + fidelity, 'unexpected captured fidelity')
        require(snap['durableSnapshot']['state'] == 'SNAPSHOT_STORAGE_STATE_COMPLETED', 'snapshot upload incomplete')
        results['snapshot'] = snap
        ate('create', 'tag', name, '--actor', name)
    finally:
        stop_proxy(process, log)

    command('kubectl-ate', 'delete', 'actor', name, '-a', NAMESPACE)
    clone = name + '-clone'
    restored = ate('create', 'actor', clone, '--template', name, '--tag', name)
    require(restored['metadata']['uid'] != created['metadata']['uid'], 'clone reused source actor')
    ate('resume', 'actor', clone)
    process, log = start_proxy(clone)
    try:
        state = http('/state')
        (EVIDENCE / f'clone-{name}.json').write_text(json.dumps(state, indent=2))
        results['clone_state'] = state
        results['clone_uid'] = restored['metadata']['uid']
        require(state['file_marker'] == marker, 'filesystem marker lost')
        require(state['marker'] == (marker if fidelity == 'MEMORY' else None), 'wrong memory restoration outcome')
        results['clone_qualification'] = qualify(clone)
    finally:
        stop_proxy(process, log)
    command('kubectl-ate', 'delete', 'actor', clone, '-a', NAMESPACE)
    command('kubectl-ate', 'delete', 'tag', name, '-a', NAMESPACE)
    command('kubectl-ate', 'delete', 'actor-template', name, '-a', NAMESPACE)
    remaining = ate('get', 'actors')
    require(not remaining.get('actors'), 'actor cleanup incomplete')
    results['result'] = 'PASS'
    (EVIDENCE / f'result-{name}.json').write_text(json.dumps(results, indent=2))
    print(json.dumps(results), flush=True)


if __name__ == '__main__':
    EVIDENCE.mkdir(exist_ok=True)
    deploy()
    for fidelity in ['MEMORY', 'ROOTFS']:
        run_case(fidelity)
    (EVIDENCE / 'summary.json').write_text(json.dumps({
        'result': 'PASS', 'substrate': 'v1.0.1', 'openshell': 'v0.1.12',
        'scope': 'native runtime qualification and Substrate microVM snapshot retention',
        'full_gateway_driver_integration': 'not run; driver prototype required',
    }, indent=2))
