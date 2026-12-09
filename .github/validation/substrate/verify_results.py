# SPDX-License-Identifier: Apache-2.0
"""Require actual passing observations from both snapshot scenarios."""

import json
from pathlib import Path
import sys

directory = Path(sys.argv[1])
summary = json.loads((directory / 'summary.json').read_text())
assert summary['result'] == 'PASS'
for fidelity in ['memory', 'rootfs']:
    result = json.loads((directory / f'result-{fidelity}.json').read_text())
    assert result['result'] == 'PASS'
    assert result['fidelity'] == fidelity.upper()
    assert result['actor_uid'] != result['clone_uid']
    assert result['fresh_qualification']['qualified'] is True
    assert result['clone_qualification']['qualified'] is True
    assert result['clone_state']['file_marker']
    assert result['snapshot']['durableSnapshot']['state'] == 'SNAPSHOT_STORAGE_STATE_COMPLETED'
    assert result['snapshot']['fidelity'] == 'SNAPSHOT_FIDELITY_' + fidelity.upper()
    if fidelity == 'memory':
        assert len(result['cycles']) == 3
        for cycle in result['cycles']:
            assert cycle['qualification']['qualified'] is True
            assert cycle['before']['marker'] == cycle['after']['marker']
        assert result['clone_state']['marker'] == result['clone_state']['file_marker']
    else:
        assert result['clone_state']['marker'] is None
print('PASS: both fidelities, three memory cycles, fresh-actor restores and qualification reports')
