FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    wget xz-utils \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir camoufox[geoip] --break-system-packages

RUN python3 -m camoufox fetch
RUN python3 -m playwright install-deps firefox

WORKDIR /app
COPY argos_check.py argos_lowest_price.py argos_run_all.sh argos_send_summary.py ./
RUN chmod +x argos_run_all.sh

# SYS_ADMIN capability must be granted at `docker run` time
# (cannot be set from inside a Dockerfile):
#   docker run --network hermes-net --cap-add=SYS_ADMIN ...
#
# No fixed ENTRYPOINT/CMD — invoke explicitly at `docker run` time, e.g.:
#   docker run ... argos-monitor ./argos_run_all.sh
#   docker run ... argos-monitor python3 argos_check.py --url ... --postcode ...
