// k6 load test for the inference service.
//
// Target (per spec §16): p99 < 2s with 50 concurrent /v1/forecast requests
// on 4 vCPU. Run via:
//
//   k6 run -e BASE=http://prom-timesfm:8080 \
//          -e PROMQL='rate(http_requests_total[5m])' \
//          tests/load/k6-forecast.js
//
// Override --vus / --duration on the CLI to scale.

import http from 'k6/http';
import { check, sleep } from 'k6';
import { Trend } from 'k6/metrics';

const BASE = __ENV.BASE || 'http://localhost:8080';
const PROMQL = __ENV.PROMQL || 'rate(http_requests_total[5m])';

export const options = {
  scenarios: {
    sustained_50_vu: {
      executor: 'constant-vus',
      vus: parseInt(__ENV.VUS || '50', 10),
      duration: __ENV.DURATION || '2m',
    },
  },
  thresholds: {
    http_req_failed:    ['rate<0.01'],
    http_req_duration:  ['p(99)<2000'],
    forecast_latency:   ['p(95)<1000', 'p(99)<2000'],
  },
};

const forecastLatency = new Trend('forecast_latency', true);

export default function () {
  const payload = JSON.stringify({
    promql: PROMQL,
    context_seconds: 86400,
    step_seconds: 60,
    horizon_steps: 60,
    quantiles: [0.1, 0.5, 0.9],
  });

  const res = http.post(`${BASE}/v1/forecast`, payload, {
    headers: { 'Content-Type': 'application/json' },
    timeout: '30s',
    tags: { name: '/v1/forecast' },
  });

  forecastLatency.add(res.timings.duration);

  check(res, {
    'status is 2xx or 4xx (data-shape errors are not load failures)': (r) =>
      (r.status >= 200 && r.status < 500),
    'has body': (r) => r.body && r.body.length > 0,
  });

  sleep(1);
}
