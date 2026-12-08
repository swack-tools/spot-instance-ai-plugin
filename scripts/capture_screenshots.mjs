#!/usr/bin/env node
/**
 * Deterministic headless Chrome screenshot generator for the Spot Instance Fleet MCP App UI.
 * Captures 6 high-DPI screenshots into site/assets/screenshots/ using synthetic fleet telemetry.
 */

import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';

const ROOT = path.resolve(import.meta.dirname, '..');
const HTML_PATH = path.join(ROOT, 'plugins', 'spot-instance', 'assets', 'dashboard.html');
const OUT_DIR = path.join(ROOT, 'site', 'assets', 'screenshots');
const CHROME_PATH = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';

function syntheticData() {
  return {
    connection_mode: 'live',
    config: { demo_mode: false, gcp_project: 'demo-gcp-project', default_geo_area: 'north_america', default_region: 'us-central1' },
    fleet: { hourly_burn_usd: 0.12, active_vms: 2, active_runners: 2 },
    budget: { total_budget_limit_usd: 10.0, accrued_spend_usd: 0.04, active_reserved_worst_case_usd: 0.18, remaining_budget_usd: 9.78, active_managed_count: 2 },
    health: { status: 'healthy', gcp_apis: ['compute', 'logging', 'monitoring', 'cloudbilling'] },
    providers: [
      { id: 'gcp', name: 'Google Cloud (GCE Spot)', status: 'active', architectures: ['x86_64', 'arm64'], features: ['Spot provisioning model', 'Native --max-run-duration + DELETE', 'Hyperdisk Balanced & Persistent Disk'] },
      { id: 'aws', name: 'Amazon Web Services (EC2 Spot)', status: 'planned', architectures: ['x86_64', 'arm64'], notes: 'Planned SpotProvider adapter for EC2 Spot Fleet and Graviton.' },
      { id: 'azure', name: 'Microsoft Azure (Spot VMs)', status: 'planned', architectures: ['x86_64', 'arm64'], notes: 'Planned SpotProvider adapter for Azure Spot VMs.' },
      { id: 'oci', name: 'Oracle Cloud (Preemptible)', status: 'planned', architectures: ['x86_64', 'arm64'], notes: 'Planned SpotProvider adapter for OCI Ampere.' },
      { id: 'hetzner', name: 'Hetzner Cloud', status: 'planned', architectures: ['x86_64', 'arm64'], notes: 'Planned SpotProvider adapter for fixed-rate EU/US instances.' },
    ],
    regions: [
      { geo_area: 'north_america', geo_label: 'North America', region: 'us-central1', location: 'Iowa, USA', lat: 41.26, lon: -95.86, price_factor: 1.0 },
      { geo_area: 'north_america', geo_label: 'North America', region: 'us-west1', location: 'Oregon, USA', lat: 45.6, lon: -121.18, price_factor: 1.0 },
      { geo_area: 'north_america', geo_label: 'North America', region: 'us-east1', location: 'South Carolina, USA', lat: 33.19, lon: -80.01, price_factor: 1.0 },
      { geo_area: 'europe', geo_label: 'Europe', region: 'europe-west4', location: 'Netherlands', lat: 53.44, lon: 6.84, price_factor: 1.05 },
      { geo_area: 'asia_pacific', geo_label: 'Asia Pacific', region: 'asia-east1', location: 'Taiwan', lat: 24.05, lon: 120.52, price_factor: 1.06 },
    ],
    deals: [
      { machine_type: 'c4d-highcpu-32', series: 'c4d', arch: 'x86_64', cpu_family: 'AMD EPYC Turin', ram_type: 'ddr5', isa_features: ['sse4_2', 'avx', 'avx2', 'avx512'], vcpu: 32, ram_gb: 64, geo_area: 'north_america', region: 'us-central1', disk_type: 'hyperdisk-balanced', disk_gb: 50, total_hourly_usd: 0.5635, estimated_run_usd: 0.5635, runtime_minutes: 60, value_per_dollar: 6928 },
      { machine_type: 'n4a-standard-16', series: 'n4a', arch: 'arm64', cpu_family: 'Google Axion N4A', ram_type: 'ddr5', isa_features: ['neon', 'asimd', 'sve', 'sve2'], vcpu: 16, ram_gb: 64, geo_area: 'north_america', region: 'us-central1', disk_type: 'hyperdisk-balanced', disk_gb: 50, total_hourly_usd: 0.2405, estimated_run_usd: 0.2405, runtime_minutes: 60, value_per_dollar: 7185 },
      { machine_type: 'c2d-highcpu-32', series: 'c2d', arch: 'x86_64', cpu_family: 'AMD EPYC Milan', ram_type: 'ddr4', isa_features: ['sse4_2', 'avx', 'avx2', 'no_avx512'], vcpu: 32, ram_gb: 64, geo_area: 'north_america', region: 'us-south1', disk_type: 'pd-balanced', disk_gb: 50, total_hourly_usd: 0.4635, estimated_run_usd: 0.4635, runtime_minutes: 60, value_per_dollar: 7042 },
      { machine_type: 'n4-highcpu-16', series: 'n4', arch: 'x86_64', cpu_family: 'Intel Emerald Rapids', ram_type: 'ddr5', isa_features: ['sse4_2', 'avx', 'avx2', 'avx512'], vcpu: 16, ram_gb: 32, geo_area: 'north_america', region: 'us-east1', disk_type: 'hyperdisk-balanced', disk_gb: 50, total_hourly_usd: 0.2597, estimated_run_usd: 0.2597, runtime_minutes: 60, value_per_dollar: 7085 },
    ],
    os_presets: [
      { id: 'ubuntu-2404-lts', label: 'Ubuntu 24.04 LTS' },
      { id: 'debian-12', label: 'Debian 12 (Bookworm)' },
      { id: 'rocky-9', label: 'Rocky Linux 9' },
    ],
    package_presets: { base: {}, 'rust-dev': {}, 'python-ml': {}, 'docker-host': {}, 'node-web': {} },
    instances: [
      { name: 'spot-dev-arm64-01', zone: 'us-central1-a', machine_type: 'n4a-standard-2', status: 'RUNNING', managed_by_plugin: true, arch: 'arm64', external_ip: '34.170.0.101', hourly_usd: 0.0322 },
      { name: 'spot-ml-x86-02', zone: 'us-west1-b', machine_type: 'e2-standard-4', status: 'RUNNING', managed_by_plugin: true, arch: 'x86_64', external_ip: '35.230.0.204', hourly_usd: 0.056 },
    ],
    telemetry: {
      mode: 'fleet',
      instances_metrics: [
        {
          name: 'spot-dev-arm64-01',
          zone: 'us-central1-a',
          machine_type: 'n4a-standard-16',
          cpu_series: [
            { end_time: '2026-11-26T22:06:00Z', cpu_pct: 12.1 },
            { end_time: '2026-11-26T22:07:00Z', cpu_pct: 28.4 },
            { end_time: '2026-11-26T22:08:00Z', cpu_pct: 56.2 },
            { end_time: '2026-11-26T22:09:00Z', cpu_pct: 42.5 },
            { end_time: '2026-11-26T22:10:00Z', cpu_pct: 19.8 },
          ],
          memory_series: [
            { end_time: '2026-11-26T22:06:00Z', used_pct: 36.0 },
            { end_time: '2026-11-26T22:07:00Z', used_pct: 41.2 },
            { end_time: '2026-11-26T22:08:00Z', used_pct: 52.8 },
            { end_time: '2026-11-26T22:09:00Z', used_pct: 49.5 },
            { end_time: '2026-11-26T22:10:00Z', used_pct: 47.1 },
          ],
          disk_io_series: [
            { end_time: '2026-11-26T22:06:00Z', total_mb_s: 5.6 },
            { end_time: '2026-11-26T22:07:00Z', total_mb_s: 15.9 },
            { end_time: '2026-11-26T22:08:00Z', total_mb_s: 24.0 },
            { end_time: '2026-11-26T22:09:00Z', total_mb_s: 11.7 },
            { end_time: '2026-11-26T22:10:00Z', total_mb_s: 4.9 },
          ],
          disk_iops_series: [
            { end_time: '2026-11-26T22:06:00Z', total_iops: 132 },
            { end_time: '2026-11-26T22:07:00Z', total_iops: 368 },
            { end_time: '2026-11-26T22:08:00Z', total_iops: 534 },
            { end_time: '2026-11-26T22:09:00Z', total_iops: 241 },
            { end_time: '2026-11-26T22:10:00Z', total_iops: 113 },
          ],
          current_memory: { used_pct: 47.1, used_gib: 30.1, cached_gib: 12.4, total_gib: 64.0 },
          current_swap: { enabled: false, used_pct: 0.0, used_gib: 0.0, total_gib: 0.0 },
          filesystems: [{ device: '/dev/nvme0n1p1', used_pct: 34.2, used_gb: 17.1, total_gb: 50.0 }],
        },
        {
          name: 'spot-ml-x86-02',
          zone: 'us-west1-b',
          machine_type: 'e2-standard-4',
          cpu_series: [
            { end_time: '2026-11-26T22:06:00Z', cpu_pct: 64.0 },
            { end_time: '2026-11-26T22:07:00Z', cpu_pct: 71.5 },
            { end_time: '2026-11-26T22:08:00Z', cpu_pct: 68.2 },
            { end_time: '2026-11-26T22:09:00Z', cpu_pct: 74.1 },
            { end_time: '2026-11-26T22:10:00Z', cpu_pct: 69.3 },
          ],
          memory_series: [
            { end_time: '2026-11-26T22:06:00Z', used_pct: 58.0 },
            { end_time: '2026-11-26T22:07:00Z', used_pct: 61.2 },
            { end_time: '2026-11-26T22:08:00Z', used_pct: 63.4 },
            { end_time: '2026-11-26T22:09:00Z', used_pct: 62.1 },
            { end_time: '2026-11-26T22:10:00Z', used_pct: 60.8 },
          ],
          disk_io_series: [
            { end_time: '2026-11-26T22:06:00Z', total_mb_s: 2.1 },
            { end_time: '2026-11-26T22:07:00Z', total_mb_s: 4.5 },
            { end_time: '2026-11-26T22:08:00Z', total_mb_s: 8.2 },
            { end_time: '2026-11-26T22:09:00Z', total_mb_s: 3.1 },
            { end_time: '2026-11-26T22:10:00Z', total_mb_s: 1.8 },
          ],
          disk_iops_series: [
            { end_time: '2026-11-26T22:06:00Z', total_iops: 44 },
            { end_time: '2026-11-26T22:07:00Z', total_iops: 98 },
            { end_time: '2026-11-26T22:08:00Z', total_iops: 176 },
            { end_time: '2026-11-26T22:09:00Z', total_iops: 62 },
            { end_time: '2026-11-26T22:10:00Z', total_iops: 39 },
          ],
          current_memory: { used_pct: 60.8, used_gib: 9.73, cached_gib: 2.1, total_gib: 16.0 },
          current_swap: { enabled: true, used_pct: 12.5, used_gib: 0.5, total_gib: 4.0 },
          filesystems: [{ device: '/dev/sda1', used_pct: 52.0, used_gb: 26.0, total_gb: 50.0 }],
        },
      ],
    },
  };
}

function hostHtml(payload) {
  return `<!doctype html><html><head><meta charset="utf-8"><style>html,body,iframe{margin:0;padding:0;width:100%;height:100%;border:0;background:#0b1220;}</style></head><body>
<iframe id="f" src="/app.html" allow="clipboard-write"></iframe>
<script>
const data = ${JSON.stringify(payload)};
const f = document.getElementById('f');
window.addEventListener('message', (ev) => {
  const m = ev.data;
  if (!m || m.jsonrpc !== '2.0') return;
  if (m.method === 'ui/initialize') {
    f.contentWindow.postMessage({
      jsonrpc: '2.0', id: m.id,
      result: {
        protocolVersion: '2026-01-26',
        hostInfo: { name: 'Antigravity', version: '2.0' },
        hostCapabilities: { serverTools: {}, message: {}, updateModelContext: {}, openLinks: {} },
        hostContext: { theme: 'dark', styles: { variables: { '--color-background-primary': '#0b1220' } } }
      }
    }, '*');
  } else if (m.method === 'ui/notifications/initialized') {
    f.contentWindow.postMessage({ jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: { structuredContent: data } }, '*');
  } else if (m.method === 'tools/call') {
    f.contentWindow.postMessage({ jsonrpc: '2.0', id: m.id, result: { content: [{ type: 'text', text: 'OK' }], structuredContent: data } }, '*');
  }
});
</script></body></html>`;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

class CdpClient {
  constructor(url) { this.ws = new WebSocket(url); this.id = 1; this.pending = new Map(); }
  connect() {
    return new Promise((resolve, reject) => {
      this.ws.addEventListener('open', resolve);
      this.ws.addEventListener('error', reject);
      this.ws.addEventListener('message', (ev) => {
        const msg = JSON.parse(String(ev.data));
        if (msg.id && this.pending.has(msg.id)) {
          const { resolve: res, reject: rej } = this.pending.get(msg.id);
          this.pending.delete(msg.id);
          if (msg.error) rej(new Error(msg.error.message));
          else res(msg.result);
        }
      });
    });
  }
  send(method, params = {}) {
    const id = this.id++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async evalApp(expr) {
    return this.send('Runtime.evaluate', {
      expression: `(() => { const doc = document.getElementById('f').contentDocument; ${expr} })()`,
      awaitPromise: true,
    });
  }
  async screenshot(outFile) {
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(outFile, Buffer.from(data, 'base64'));
  }
  close() { this.ws.close(); }
}

async function main() {
  fs.mkdirSync(OUT_DIR, { recursive: true });
  const appHtml = fs.readFileSync(HTML_PATH, 'utf8');
  const payload = syntheticData();
  const server = http.createServer((req, res) => {
    if (req.url?.startsWith('/app.html')) {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(appHtml);
    } else {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(hostHtml(payload));
    }
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const baseUrl = `http://127.0.0.1:${server.address().port}`;
  const profileDir = fs.mkdtempSync(path.join(os.tmpdir(), 'spot-chrome-'));
  const chrome = spawn(CHROME_PATH, ['--headless=new', '--disable-gpu', '--no-sandbox', '--remote-debugging-port=0', `--user-data-dir=${profileDir}`, 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });

  try {
    const wsUrl = await new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('Chrome DevTools timeout')), 15000);
      chrome.stderr.on('data', (chunk) => {
        const m = String(chunk).match(/DevTools listening on (ws:\/\/[^\s]+)/);
        if (m) { clearTimeout(t); resolve(m[1]); }
      });
    });
    const targets = await (await fetch(wsUrl.replace(/^ws:/, 'http:').replace(/\/devtools\/browser\/.*$/, '/json/list'))).json();
    const cdp = new CdpClient(targets.find((t) => t.type === 'page').webSocketDebuggerUrl);
    await cdp.connect();
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 2, mobile: false });
    await cdp.send('Page.navigate', { url: `${baseUrl}/host.html` });
    await sleep(900);

    // 1. Geo Map
    await cdp.evalApp(`doc.querySelector('[data-tab="geomap"]').click();`);
    await sleep(350);
    await cdp.screenshot(path.join(OUT_DIR, '01-regional-fleet-topology.png'));
    console.log('Captured 01-regional-fleet-topology.png');

    // 2. Deal Finder
    await cdp.evalApp(`doc.querySelector('[data-tab="deals"]').click();`);
    await sleep(350);
    await cdp.screenshot(path.join(OUT_DIR, '02-runner-pools-and-leases.png'));
    console.log('Captured 02-runner-pools-and-leases.png');

    // 3. Launch Studio
    await cdp.evalApp(`doc.querySelector('[data-tab="launch"]').click();`);
    await sleep(350);
    await cdp.screenshot(path.join(OUT_DIR, '03-dedicated-builders-modal.png'));
    console.log('Captured 03-dedicated-builders-modal.png');

    // 4. Instances & SSH
    await cdp.evalApp(`doc.querySelector('[data-tab="instances"]').click();`);
    await sleep(350);
    await cdp.screenshot(path.join(OUT_DIR, '04-spot-shape-qualifier.png'));
    console.log('Captured 04-spot-shape-qualifier.png');

    // 5. Cloud Ops
    await cdp.evalApp(`doc.querySelector('[data-tab="ops"]').click();`);
    await sleep(350);
    await cdp.screenshot(path.join(OUT_DIR, '05-oom-and-scaling-guard.png'));
    console.log('Captured 05-oom-and-scaling-guard.png');

    // 6. Budget & Clouds
    await cdp.evalApp(`doc.querySelector('[data-tab="budget"]').click();`);
    await sleep(350);
    await cdp.screenshot(path.join(OUT_DIR, '06-spend-and-settings.png'));
    console.log('Captured 06-spend-and-settings.png');

    cdp.close();
  } finally {
    chrome.kill('SIGKILL');
    server.close();
    try { fs.rmSync(profileDir, { recursive: true, force: true }); } catch {}
  }
}

main().catch((err) => { console.error(err); process.exit(1); });
