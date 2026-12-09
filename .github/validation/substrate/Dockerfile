# SPDX-License-Identifier: Apache-2.0
FROM python:3.11-slim
COPY openshell-sandbox /usr/local/bin/openshell-sandbox
COPY workload.py /opt/workload.py
USER 0
ENTRYPOINT ["python3", "-u", "/opt/workload.py", "--host", "0.0.0.0", "--port", "8080"]
