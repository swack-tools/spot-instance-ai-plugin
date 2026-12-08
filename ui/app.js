import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';

const app = new App({ name: 'Spot Instance Coordinator', version: '1.0.0' }, {});

let state = null;
let activeTab = 'fleet'; // 'fleet' | 'ops' | 'finder' | 'billing'
let showSettings = false;
let banner = { msg: '', isError: false };
let receivedInitialResult = false;
let busy = false;
let copiedKey = '';
let copyTimer = null;

// Fleet & SSH state
let selectedVmNames = new Set();
let pendingDeleteName = '';
let pendingBulkDelete = false;
let deletingVmNames = new Set();
let bulkDeleting = false;
let stoppingPollTimer = null;
let stoppingPollTicks = 0;
let diskSweepPreview = null;
let opsInstallPreview = null;

// SSH / SSHD Modal state
let sshModal = null; // { target: string | 'all', zone?: string, ip?: string, sshInfo?: object, sshdPreview?: object, loading?: boolean }
let sshdDraft = {
  use_defaults: true,
  pubkey_auth: true,
  password_auth: false,
  allow_tcp_forwarding: true,
  allow_agent_forwarding: false,
  gateway_ports: 'no',
  client_alive_interval: 30,
  max_sessions: 200,
  port: 22,
  include_local_keys: true,
  disable_oslogin: false,
  sync_local_ssh_config: true,
  extra_public_keys: '',
  custom_lines: '',
};

// Quick Launch Modal state
let launchModalOpen = false;
let launchPreview = null;
let launchDraft = {
  name: 'spot-vm-01',
  machine_type: 'c4d-highcpu-8',
  region: 'us-central1',
  os_preset: 'ubuntu-2404-lts',
  disk_gb: 20,
  disk_type: 'hyperdisk-balanced',
  idle_shutdown_minutes: 30,
  max_runtime_minutes: 0,
  floor: false,
  install_ops_agent: true,
  configure_native_sshd: true,
  sccache_nvme: false,
  sccache_dir: '/mnt/sccache',
  sccache_gcs_bucket: '',
  package_bundles: ['base'],
  packages: '',
  custom_sshd_lines: '',
  extra_ssh_keys: '',
  service_account: '',
  network_tier: 'STANDARD',
  access_mode: 'external',
  ssh_alias_prefix: 'spot-',
  use_requirements: false,
  req_arch: 'x86_64',
  req_isa: 'avx512',
  req_min_vcpu: 32,
  req_min_ram_gb: 64,
  req_runner_vcpu: 8,
  req_runner_ram_gb: 16,
  req_auto_shape: true,
  gh_enabled: false,
  gh_target: '',
  gh_runner_count: 'auto',
  gh_labels: 'self-hosted,linux,spot',
  gh_ephemeral: true,
  gh_secret: '',
};

// Observability state
let opsAutoLoaded = false;
let opsWindowMinutes = 30;
let opsRefreshSeconds = 5;
let opsLiveProbeAuto = true;
let opsPollTimer = null;
let opsPollInFlight = false;
let opsPollTickCount = 0;
let opsVmFilter = 'all';
let opsLiveProbes = {}; // { [name]: probeObj }
let probeHistoryByVm = {}; // { [name]: Array<{ end_time, cpu_pct, used_pct, load_1m }> }
let opsLogsByVm = {}; // { [name]: { serial, logs } }
const pollErrors = { telemetry: '', live_probe: '', instances: '', billing: '' };
let pollError = '';

// Billing state
let billingScope = 'all'; // 'all' | 'project' | 'compute'
let billingView = 'daily'; // 'daily' | 'weekly' | 'monthly'
let billingMonthFilter = 'recent45'; // 'recent45' | 'all' | 'YYYYMM'
let billingAutoLoaded = false;
let billingLoading = false;
let billingShowSettings = false;
let expandedBillingKeys = new Set();
let billingCreditDraft = { name: '', initial_usd: '', start_date: '', expires_on: '' };
let launchAdvOpen = false;
let hoveredChartId = '';
const chartDataRegistry = {}; // { [chartId]: { title, unit, maxVal, seriesData, ... } }

// Spot Finder state
let finderQuery = '';
let finderArch = 'all'; // 'all' | 'x86_64' | 'arm64'
let finderGeo = 'all';
let finderRegion = '';
let finderMinVcpu = 1;
let finderIsa = 'all';
let finderRam = 'all';
let finderSort = 'value';
let finderCheckQuotas = false;
let dealsFetching = false;
let dealsReqCounter = 0;

const PALETTE = ['#38bdf8', '#22c55e', '#f59e0b', '#a855f7', '#ef4444', '#14b8a6', '#ec4899', '#84cc16', '#f97316', '#6366f1'];

function esc(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function suggestVmName(archHint = 'spot', shapeHint = '') {
  const slug = String(shapeHint || archHint || 'vm')
    .toLowerCase()
    .replace(/[^a-z0-9-]/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 18);
  const suffix = String(Date.now()).slice(-4);
  return `spot-${slug || 'vm'}-${suffix}`;
}

function formatDuration(sec) {
  if (sec == null || Number.isNaN(Number(sec))) return '—';
  const s = Math.max(0, Math.floor(Number(sec)));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m`;
  return `${s}s`;
}

function formatTimeHHMM(isoStr) {
  if (!isoStr) return '';
  try {
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return '';
    return d.toTimeString().slice(0, 5);
  } catch {
    return '';
  }
}

function formatTimeHHMMSS(isoStr) {
  if (!isoStr) return '';
  try {
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return '';
    return d.toTimeString().slice(0, 8);
  } catch {
    return '';
  }
}

function parseIsoMs(isoStr) {
  if (!isoStr) return Number.NaN;
  const ms = Date.parse(isoStr);
  return Number.isFinite(ms) ? ms : Number.NaN;
}

function archDisplay(arch) {
  if (arch === 'x86_64') return 'AMD64';
  if (arch === 'arm64') return 'ARM64';
  return String(arch || 'unknown').toUpperCase();
}

function copyText(text, id) {
  if (!text) return;
  const markCopied = () => {
    copiedKey = id;
    if (copyTimer) clearTimeout(copyTimer);
    render();
    copyTimer = setTimeout(() => {
      copiedKey = '';
      render();
    }, 1500);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(markCopied).catch(() => fallbackCopy(text, markCopied));
  } else {
    fallbackCopy(text, markCopied);
  }
}

function fallbackCopy(text, onDone) {
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    document.execCommand('copy');
    document.body.removeChild(ta);
    onDone();
  } catch {
    setBanner(`Copy manually: ${text}`, false);
  }
}

function parseInitialParams() {
  try {
    const hash = (window.location.hash || '').replace(/^#/, '');
    const qs = window.location.search || '';
    const params = new URLSearchParams(hash.includes('=') ? hash : qs);
    const v = params.get('view');
    if (v === 'fleet' || v === 'instances') activeTab = 'fleet';
    else if (v === 'ops') activeTab = 'ops';
    else if (v === 'finder' || v === 'deals' || v === 'geomap') activeTab = 'finder';
    else if (v === 'billing' || v === 'budget') activeTab = 'billing';
  } catch {}
}

function setBanner(msg, isError = false) {
  banner = { msg: msg || '', isError: Boolean(isError) };
  render();
}

function mergeDashboardState(sc) {
  if (!sc || typeof sc !== 'object') return;
  if (!state) {
    state = sc;
    return;
  }
  if (Array.isArray(sc.deals)) state.deals = sc.deals;
  if (Array.isArray(sc.instances)) {
    state.instances = sc.instances;
    const runningNames = new Set(sc.instances.map((v) => v.name));
    selectedVmNames = new Set([...selectedVmNames].filter((n) => runningNames.has(n)));
    deletingVmNames = new Set([...deletingVmNames].filter((n) => runningNames.has(n)));
    const runningOnly = sc.instances.filter((v) => v.status === 'RUNNING');
    const hourlyBurn = runningOnly.reduce((acc, v) => acc + Number(v.hourly_usd || 0), 0);
    state.fleet = {
      ...(state.fleet || {}),
      hourly_burn_usd: Number(hourlyBurn.toFixed(4)),
      active_vms: sc.instances.length,
      spot_vms: sc.instances.filter((v) => v.is_spot || v.provisioning_model === 'SPOT').length,
      standard_vms: sc.instances.filter((v) => v.provisioning_model === 'STANDARD').length,
      active_runners: sc.instances.filter((v) => v.managed_by_plugin).length,
      total_vcpu: runningOnly.reduce((acc, v) => acc + Number(v.vcpu || 0), 0),
      total_ram_gb: Number(runningOnly.reduce((acc, v) => acc + Number(v.ram_gb || 0), 0).toFixed(1)),
    };
  }
  if (sc.fleet) state.fleet = sc.fleet;
  if (sc.budget) state.budget = sc.budget;
  if (sc.billing && typeof sc.billing === 'object') state.billing = sc.billing;
  if (sc.mode === 'billing') state.billing = sc;
  if (sc.health) state.health = sc.health;
  if (sc.config) state.config = sc.config;
  if (sc.connection_mode) state.connection_mode = sc.connection_mode;
  if (sc.updated_at) state.updated_at = sc.updated_at;
  if (sc.fleet_telemetry && typeof sc.fleet_telemetry === 'object') {
    const ft = sc.fleet_telemetry;
    const hasMetrics = Array.isArray(ft.instances_metrics) && ft.instances_metrics.length > 0;
    const hasErr = Boolean(ft.error || (Array.isArray(ft.errors) && ft.errors.length > 0));
    if (hasMetrics || hasErr) {
      state.fleet_telemetry = ft;
      if (ft.updated_at) state.updated_at = ft.updated_at;
    }
  }
  if (sc.mode === 'fleet' || Array.isArray(sc.instances_metrics)) {
    state.fleet_telemetry = sc;
    state.updated_at = sc.updated_at || new Date().toISOString();
  }
  if (sc.mode === 'live_probe' && Array.isArray(sc.probes)) {
    const sampleFallbackTs = sc.updated_at || new Date().toISOString();
    sc.probes.forEach((p) => {
      if (!p?.name) return;
      opsLiveProbes[p.name] = p;
      if (p.ok) {
        const hist = probeHistoryByVm[p.name] || (probeHistoryByVm[p.name] = []);
        const ts = p.probed_at || sampleFallbackTs;
        if (!hist.length || hist[hist.length - 1].end_time !== ts) {
          hist.push({
            end_time: ts,
            cpu_pct: p.cpu_pct != null ? Number(p.cpu_pct) : null,
            used_pct: p.mem_used_pct != null ? Number(p.mem_used_pct) : null,
            load_1m: p.load_1m != null ? Number(p.load_1m) : null,
          });
          if (hist.length > 60) hist.splice(0, hist.length - 60);
        }
      }
    });
    state.updated_at = sc.updated_at || new Date().toISOString();
  }
  if (sc.telemetry) {
    state.telemetry = sc.telemetry;
  } else if (sc.instance_name && (sc.metrics || sc.cloud_logging_entries || sc.serial_bootstrap_tail)) {
    state.telemetry = sc;
    opsLogsByVm[sc.instance_name] = {
      serial: sc.serial_bootstrap_tail || [],
      logs: sc.cloud_logging_entries || [],
    };
    if (sc.metrics) {
      if (!state.fleet_telemetry || !Array.isArray(state.fleet_telemetry.instances_metrics)) {
        state.fleet_telemetry = {
          mode: 'fleet',
          project: sc.project || state?.config?.gcp_project || '',
          window_minutes: sc.window_minutes || opsWindowMinutes,
          updated_at: sc.updated_at || new Date().toISOString(),
          instances_metrics: [],
          errors: sc.errors || [],
        };
      }
      const instRec = (state.instances || []).find((v) => v.name === sc.instance_name) || {};
      const mergedItem = {
        id: sc.instance_id || instRec.id || sc.instance_name,
        name: sc.instance_name,
        zone: sc.zone || instRec.zone || '',
        machine_type: instRec.machine_type || '',
        arch: instRec.arch || 'unknown',
        vcpu: instRec.vcpu,
        ram_gb: instRec.ram_gb,
        hourly_usd: instRec.hourly_usd,
        external_ip: instRec.external_ip,
        provisioning_model: instRec.provisioning_model,
        managed_by_plugin: instRec.managed_by_plugin,
        uptime_seconds: instRec.uptime_seconds,
        window_minutes: sc.window_minutes || opsWindowMinutes,
        ...sc.metrics,
      };
      const arr = state.fleet_telemetry.instances_metrics;
      const idx = arr.findIndex((m) => m.name === sc.instance_name);
      if (idx >= 0) arr[idx] = { ...arr[idx], ...mergedItem };
      else arr.push(mergedItem);
      if (Array.isArray(sc.errors)) state.fleet_telemetry.errors = sc.errors;
    }
    state.updated_at = sc.updated_at || new Date().toISOString();
  }
}

function shouldDeferPollRender() {
  if (launchModalOpen || sshModal || showSettings || billingShowSettings || hoveredChartId) return true;
  const ae = document.activeElement;
  if (ae && (ae.tagName === 'SELECT' || ae.tagName === 'TEXTAREA' || (ae.tagName === 'INPUT' && ae.type !== 'checkbox'))) {
    return true;
  }
  return false;
}

function safeRenderAfterPoll() {
  if (shouldDeferPollRender()) {
    const badgeEl = document.getElementById('hdr-updated-badge');
    if (badgeEl && state?.updated_at) {
      badgeEl.textContent = `Updated ${formatTimeHHMMSS(state.updated_at)}`;
    }
    return;
  }
  render();
}

function inferPollErrorKey(name, args = {}) {
  if (name === 'spot_ops_telemetry') return args?.live_probe ? 'live_probe' : 'telemetry';
  if (name === 'spot_instances') return 'instances';
  if (name === 'spot_budget' && args?.action === 'billing_report') return 'billing';
  return name || 'default';
}

function syncPollError() {
  const msgs = [...new Set(Object.values(pollErrors).filter(Boolean))];
  pollError = msgs.join(' · ');
}

async function callTool(name, args = {}, label = '') {
  if (busy) return null;
  busy = true;
  if (label) {
    banner = { msg: `${label}...`, isError: false };
    render();
  }
  let timeoutId = null;
  try {
    const toolPromise = app.callServerTool({ name, arguments: args });
    const timeoutPromise = new Promise((_, reject) => {
      timeoutId = setTimeout(() => reject(new Error(`${name} timed out after 90s`)), 90000);
    });
    const res = await Promise.race([toolPromise, timeoutPromise]);
    if (res?.isError) {
      const txt = (res.content || []).map((c) => c.text || '').join(' ');
      setBanner(txt || `${name} failed`, true);
      return null;
    }
    const sc = res?.structuredContent;
    if (sc) {
      if (name === 'spot_dashboard') {
        const prevFleetTel = state?.fleet_telemetry;
        const prevBilling = state?.billing;
        const ft = sc.fleet_telemetry;
        const incomingHasTel = Boolean(
          ft && (
            (Array.isArray(ft.instances_metrics) && ft.instances_metrics.length > 0)
            || ft.error
            || (Array.isArray(ft.errors) && ft.errors.length > 0)
          )
        );
        state = sc;
        if (!incomingHasTel && sc.connection_mode !== 'live_error' && prevFleetTel?.instances_metrics?.length) {
          state.fleet_telemetry = prevFleetTel;
        }
        if (!sc.billing && prevBilling) {
          state.billing = prevBilling;
        }
        if (Array.isArray(sc.instances)) pollErrors.instances = '';
        const activeFt = state?.fleet_telemetry;
        if (activeFt && Array.isArray(activeFt.instances_metrics) && activeFt.instances_metrics.length && !activeFt.error && !(activeFt.errors || []).length) {
          pollErrors.telemetry = '';
        }
        syncPollError();
        syncStoppingRefresh();
      } else {
        mergeDashboardState(sc);
        if (name === 'spot_ops_telemetry') {
          const slot = inferPollErrorKey(name, args);
          if (sc.error) pollErrors[slot] = sc.error;
          else if (Array.isArray(sc.errors) && sc.errors.length) pollErrors[slot] = sc.errors[0];
          else pollErrors[slot] = '';
          syncPollError();
        } else if (name === 'spot_instances') {
          pollErrors.instances = '';
          syncPollError();
          syncStoppingRefresh();
        }
      }
      if (label && banner.msg === `${label}...` && !banner.isError) {
        banner = { msg: '', isError: false };
      }
    }
    return sc || null;
  } catch (err) {
    setBanner(err?.message || String(err), true);
    return null;
  } finally {
    if (timeoutId) clearTimeout(timeoutId);
    busy = false;
    render();
  }
}

async function callToolSilent(name, args = {}, skipRender = false, errKey = '') {
  const slot = errKey || inferPollErrorKey(name, args);
  try {
    const res = await app.callServerTool({ name, arguments: args });
    if (res?.isError) {
      const txt = (res.content || []).map((c) => c.text || '').join(' ');
      pollErrors[slot] = txt || `${name} failed`;
      syncPollError();
      if (!skipRender) safeRenderAfterPoll();
      return null;
    }
    const sc = res?.structuredContent;
    if (sc) {
      mergeDashboardState(sc);
      if (sc.error) pollErrors[slot] = sc.error;
      else if (Array.isArray(sc.errors) && sc.errors.length) pollErrors[slot] = sc.errors[0];
      else pollErrors[slot] = '';
    } else {
      pollErrors[slot] = '';
    }
    syncPollError();
    if (!skipRender) safeRenderAfterPoll();
    return sc || null;
  } catch (err) {
    pollErrors[slot] = err?.message || String(err);
    syncPollError();
    if (!skipRender) safeRenderAfterPoll();
    return null;
  }
}

async function pollObservabilityTick() {
  if (opsPollInFlight || busy) return;
  opsPollInFlight = true;
  opsPollTickCount += 1;
  try {
    const calls = [
      callToolSilent('spot_ops_telemetry', { instance_name: 'all', window_minutes: opsWindowMinutes }, true, 'telemetry'),
    ];
    if (opsLiveProbeAuto) {
      const target = opsVmFilter === 'all' ? 'all' : opsVmFilter;
      calls.push(callToolSilent('spot_ops_telemetry', { instance_name: target, live_probe: true }, true, 'live_probe'));
    } else {
      pollErrors.live_probe = '';
      syncPollError();
    }
    if (opsPollTickCount % 3 === 0) {
      calls.push(callToolSilent('spot_instances', {}, true, 'instances'));
    }
    await Promise.allSettled(calls);
    safeRenderAfterPoll();
  } finally {
    opsPollInFlight = false;
  }
}

function maybeInitialTelemetryLoad() {
  if (opsAutoLoaded || !state?.instances?.length) return;
  opsAutoLoaded = true;
  if (activeTab === 'ops') {
    pollObservabilityTick();
  } else if (!state?.fleet_telemetry?.instances_metrics?.length) {
    callToolSilent('spot_ops_telemetry', { instance_name: 'all', window_minutes: opsWindowMinutes }, false, 'telemetry');
  }
}

async function refreshBillingReport(forceRefresh = false, showLabel = false) {
  billingLoading = true;
  if (showLabel) render();
  try {
    const args = { action: 'billing_report', scope: billingScope, months: 6, force_refresh: Boolean(forceRefresh) };
    if (showLabel) {
      await callTool('spot_budget', args, forceRefresh ? 'Refreshing billing' : 'Loading billing');
    } else {
      await callToolSilent('spot_budget', args, false, 'billing');
    }
  } finally {
    billingLoading = false;
    safeRenderAfterPoll();
  }
}

function maybeInitialBillingLoad() {
  if (billingAutoLoaded) return;
  if (state?.billing && state.billing.scope === billingScope && Array.isArray(state.billing.statements)) {
    billingAutoLoaded = true;
    return;
  }
  billingAutoLoaded = true;
  refreshBillingReport(false, false);
}

async function refreshSpotDeals() {
  const reqId = ++dealsReqCounter;
  dealsFetching = true;
  render();
  const args = {
    provider: 'gcp',
    arch: finderArch,
    geo_area: finderGeo,
    region: finderRegion || undefined,
    min_vcpu: finderMinVcpu,
    ram_type: finderRam === 'all' ? undefined : finderRam,
    required_isa: finderIsa === 'all' ? undefined : [finderIsa],
    check_quotas: finderCheckQuotas,
    filter_quota_exceeded: false,
    sort_by: finderSort,
    limit: 40,
  };
  try {
    const res = await app.callServerTool({ name: 'spot_find_deals', arguments: args });
    if (reqId !== dealsReqCounter) return;
    if (res?.isError) {
      const txt = (res.content || []).map((c) => c.text || '').join(' ');
      setBanner(txt || 'Failed to query deals', true);
      return;
    }
    if (res?.structuredContent) {
      mergeDashboardState(res.structuredContent);
    }
  } catch (err) {
    if (reqId === dealsReqCounter) {
      setBanner(err?.message || String(err), true);
    }
  } finally {
    if (reqId === dealsReqCounter) {
      dealsFetching = false;
      render();
    }
  }
}

function syncStoppingRefresh() {
  const hasStopping = (state?.instances || []).some((v) => v.status === 'STOPPING' || v.status === 'TERMINATING');
  if (!hasStopping) {
    if (stoppingPollTimer) {
      clearInterval(stoppingPollTimer);
      stoppingPollTimer = null;
    }
    stoppingPollTicks = 0;
    return;
  }
  if (stoppingPollTimer) return;
  stoppingPollTicks = 0;
  stoppingPollTimer = setInterval(async () => {
    stoppingPollTicks += 1;
    if (stoppingPollTicks > 40) {
      clearInterval(stoppingPollTimer);
      stoppingPollTimer = null;
      return;
    }
    if (!busy && !bulkDeleting) {
      await callToolSilent('spot_instances', {}, false, 'instances');
      syncStoppingRefresh();
    }
  }, 3000);
}

function syncOpsAutoRefresh() {
  if (opsPollTimer) {
    clearInterval(opsPollTimer);
    opsPollTimer = null;
  }
  if (activeTab === 'ops' && opsRefreshSeconds > 0) {
    opsPollTimer = setInterval(() => {
      if (activeTab === 'ops' && !busy && !opsPollInFlight) {
        pollObservabilityTick();
      }
    }, opsRefreshSeconds * 1000);
  }
}

function canDeleteVm(vm) {
  if (!vm) return false;
  if (vm.managed_by_plugin || vm.is_spot || vm.can_delete_default || vm.provisioning_model === 'SPOT') return true;
  const prefixes = state?.config?.allowed_name_prefixes || ['spot-'];
  const lowerName = String(vm.name || '').toLowerCase();
  return prefixes.some((p) => p && lowerName.startsWith(String(p).toLowerCase()));
}

function sshCommandsForVm(vm) {
  const alias = vm.ssh_alias || `spot-${vm.name}`;
  const proj = state?.config?.gcp_project || '<project>';
  return {
    aliasCmd: `ssh ${alias}`,
    ipCmd: vm.external_ip ? `ssh ${vm.external_ip}` : '',
    gcloudCmd: `gcloud compute ssh ${vm.name} --zone=${vm.zone} --project=${proj}`,
  };
}

function modeBadge() {
  const mode = state?.connection_mode || 'live';
  if (mode === 'live') return '<span class="pill pill-ok">Live GCP</span>';
  if (mode === 'live_error') return '<span class="pill pill-err">Live Error</span>';
  return '<span class="pill pill-warn">Demo Mode</span>';
}

function renderSettingsPopover() {
  if (!showSettings) return '';
  const cfg = state?.config || {};
  const isDemo = state?.connection_mode === 'demo';
  const regions = state?.regions || [];
  const geoAreas = [
    ['north_america', 'North America'],
    ['europe', 'Europe'],
    ['asia_pacific', 'Asia Pacific'],
    ['south_america', 'South America'],
    ['middle_east', 'Middle East'],
  ];
  return `
    <div class="popover">
      <div class="sec-hdr">
        <b>Coordinator Settings</b>
        <div class="badges">
          <button class="btn btn-sm" id="btn-toggle-mode">${isDemo ? 'Switch to Live GCP' : 'Switch to Demo Mode'}</button>
          <button class="btn btn-sm" id="btn-close-settings">Close</button>
        </div>
      </div>
      <div class="form-grid">
        <label>GCP Project ID<input id="cfg-project" value="${esc(cfg.gcp_project || '')}" placeholder="auto from gcloud" /></label>
        <label>Default Geo-Area<select id="cfg-geo-area">${geoAreas.map(([id, lbl]) => `<option value="${esc(id)}" ${cfg.default_geo_area === id ? 'selected' : ''}>${esc(lbl)}</option>`).join('')}</select></label>
        <label>Default Region<select id="cfg-region">${regions.map((r) => `<option value="${esc(r.region)}" ${cfg.default_region === r.region ? 'selected' : ''}>${esc(r.region)} (${esc(r.location)})</option>`).join('')}</select></label>
        <label>Hook Policy<select id="cfg-hook-mode"><option value="enforce" ${cfg.hook_mode === 'enforce' ? 'selected' : ''}>enforce</option><option value="warn" ${cfg.hook_mode === 'warn' ? 'selected' : ''}>warn</option><option value="off" ${cfg.hook_mode === 'off' ? 'selected' : ''}>off</option></select></label>
        <label>Allowed Delete Prefixes<input id="cfg-prefixes" value="${esc((cfg.allowed_name_prefixes || ['spot-']).join(','))}" /></label>
      </div>
      <div class="badges">
        <button class="btn btn-sm btn-primary" id="btn-save-settings">Save Settings</button>
      </div>
    </div>
  `;
}

function formatShortDate(isoDay) {
  if (!isoDay) return '';
  try {
    const parts = String(isoDay).split('-');
    if (parts.length !== 3) return isoDay;
    const months = ['', 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    const m = months[Number(parts[1])] || parts[1];
    return `${m} ${Number(parts[2])}`;
  } catch {
    return isoDay;
  }
}

function renderHeader() {
  const fleet = state?.fleet || {};
  const cfg = state?.config || {};
  const budget = state?.budget || {};
  const health = state?.health || {};
  const billing = state?.billing || null;
  const activeVms = Number(fleet.active_vms ?? (state?.instances || []).length);
  const spotVms = Number(fleet.spot_vms ?? activeVms);
  const stdVms = Number(fleet.standard_vms ?? 0);
  const managedVms = Number(fleet.active_runners ?? 0);
  const totalVcpu = Number(fleet.total_vcpu ?? 0);
  const totalRam = Number(fleet.total_ram_gb ?? 0);
  const burn = Number(fleet.hourly_burn_usd ?? 0);
  const daily = burn * 24;
  const accruedUsd = Number(budget.accrued_spend_usd ?? 0);
  const vmsMetrics = state?.fleet_telemetry?.instances_metrics || [];
  const opsCount = vmsMetrics.filter((v) => v.metrics_source === 'ops_agent').length;
  const hypCount = vmsMetrics.filter((v) => v.metrics_source !== 'ops_agent').length;
  const probedCount = Object.values(opsLiveProbes).filter((p) => p?.ok).length;

  let opsLabel = '0 VMs';
  let opsSub = '';
  if (state?.connection_mode === 'live_error') {
    opsLabel = 'Live Error';
    opsSub = 'Check connection';
  } else if (vmsMetrics.length) {
    opsLabel = `${opsCount}/${vmsMetrics.length} Ops Agent`;
    const parts = [];
    if (hypCount) parts.push(`${hypCount} hypervisor`);
    if (probedCount) parts.push(`${probedCount} SSH probed`);
    opsSub = parts.join(' · ') || '120s hostmetrics';
  } else if (probedCount) {
    opsLabel = `${probedCount}/${activeVms} SSH`;
    opsSub = 'Live probe active';
  } else if (activeVms) {
    opsLabel = 'Syncing...';
    opsSub = 'Click Observe for charts';
  }

  const curStmt = billing?.current_statement || null;
  const lastStmt = billing?.last_statement || null;
  const bCredits = billing?.credits || null;
  let billingHdrTitle = curStmt ? `Billing (${curStmt.short_label})` : 'Billing';
  let billingHdrVal = 'Syncing...';
  let billingHdrSub = 'BigQuery billing statements';
  if (!billing && billingLoading) {
    billingHdrVal = 'Loading...';
  } else if (billing?.source === 'unconfigured') {
    billingHdrVal = 'Setup BQ';
    billingHdrSub = 'Click to configure BigQuery export';
  } else if (billing?.source === 'error') {
    billingHdrVal = '<span class="pill pill-err">BQ Error</span>';
    billingHdrSub = String(billing.error || 'Check BigQuery permissions').slice(0, 48);
  } else if (billing) {
    const curNet = Number(curStmt?.net_due_usd ?? 0);
    let lastPill = '';
    if (lastStmt) {
      const lNet = Number(lastStmt.net_due_usd ?? 0);
      if (lastStmt.status === 'pending_payment') {
        lastPill = `<span class="pill pill-warn">${esc(lastStmt.short_label)} $${lNet.toFixed(2)} due</span>`;
      } else if (lastStmt.status === 'paid') {
        lastPill = `<span class="pill pill-ok">${esc(lastStmt.short_label)} paid</span>`;
      }
    }
    billingHdrVal = `$${curNet.toFixed(2)} ${lastPill}`;
    const totalCredLeft = Number(bCredits?.total_remaining_usd ?? 0);
    if (totalCredLeft > 0.005) {
      billingHdrSub = `Credits: $${totalCredLeft.toFixed(2)} left`;
    } else if (bCredits?.ai_ultra_enabled && bCredits?.next_drop_date) {
      billingHdrSub = `Credits: $0 · +$${Number(bCredits.ai_ultra_monthly_usd || 100).toFixed(0)} ${formatShortDate(bCredits.next_drop_date)}`;
    } else {
      billingHdrSub = `${billing.scope === 'all' ? 'All account' : billing.scope} · Reset 1st`;
    }
  }

  const healthPill = health.status && health.status !== 'healthy'
    ? `<span class="pill ${health.status === 'error' ? 'pill-err' : 'pill-warn'}">${esc(health.status)}</span>`
    : '';

  return `
    <div class="hdr">
      <div>
        <h1>Spot Instance Coordinator ${modeBadge()} ${healthPill} ${cfg.gcp_project ? `<span class="pill">${esc(cfg.gcp_project)}</span>` : ''}</h1>
        <div class="sub">Quick Spot VM lifecycle, native SSH / dynamic sshd configs, live observability, Spot deals, and BigQuery billing</div>
      </div>
      <div class="badges">
        <button class="btn btn-primary" id="btn-open-new-vm">+ New Spot VM</button>
        <button class="btn" id="btn-toggle-settings">Settings</button>
        <button class="btn" id="btn-refresh">Refresh</button>
      </div>
    </div>
    ${renderSettingsPopover()}
    <div class="kpi-grid">
      <div class="kpi">
        <div class="kpi-label">Active VMs</div>
        <div class="kpi-val">${activeVms} <span class="sub">(${spotVms} Spot${stdVms ? `, ${stdVms} Std` : ''})</span></div>
        <div class="kpi-sub">${managedVms} plugin-managed</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Fleet Capacity</div>
        <div class="kpi-val">${totalVcpu} vCPU · ${totalRam} GiB</div>
        <div class="kpi-sub">Running compute pool</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Est. Hourly Rate</div>
        <div class="kpi-val">$${burn.toFixed(4)}/hr <span class="sub">(~$${daily.toFixed(2)}/d)</span></div>
        <div class="kpi-sub">Accrued: $${accruedUsd.toFixed(4)} (${budget.active_managed_count ?? managedVms} tracked)</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Telemetry</div>
        <div class="kpi-val">${esc(opsLabel)}</div>
        ${opsSub ? `<div class="kpi-sub">${esc(opsSub)}</div>` : ''}
      </div>
      <div class="kpi kpi-clickable" id="kpi-billing-jump" title="Open 4 Billing tab">
        <div class="kpi-label">${esc(billingHdrTitle)}</div>
        <div class="kpi-val">${billingHdrVal}</div>
        <div class="kpi-sub">${esc(billingHdrSub)}</div>
      </div>
    </div>
  `;
}

function renderTabs() {
  const vmCount = (state?.instances || []).length;
  const tabs = [
    ['fleet', `1 Fleet & SSH (${vmCount})`],
    ['ops', '2 Observability'],
    ['finder', '3 Spot Finder'],
    ['billing', '4 Billing'],
  ];
  const pollStatus = activeTab === 'ops'
    ? (opsRefreshSeconds > 0
      ? `<span class="pill ${pollError ? 'pill-err' : 'pill-info'}">${pollError ? 'Poll Error' : `Live ${opsRefreshSeconds}s${opsLiveProbeAuto ? '+SSH' : ''}`}</span>`
      : '<span class="pill">Auto: Off</span>')
    : '';
  return `
    <div class="tabs">
      <div class="tab-list">
        ${tabs.map(([id, label]) => `<button class="tab ${activeTab === id ? 'tab-active' : ''}" data-tab="${id}">${label}</button>`).join('')}
      </div>
      <div class="badges">
        ${pollStatus}
        <span class="sub" id="hdr-updated-badge">${state?.updated_at ? `Updated ${formatTimeHHMMSS(state.updated_at)}` : ''}</span>
      </div>
    </div>
  `;
}

function renderOpsInstallBanner() {
  if (!opsInstallPreview) return '';
  if (opsInstallPreview.status === 'dry_run') {
    const rows = (opsInstallPreview.targets || [])
      .map((t) => {
        const badge =
          t.readiness === 'ready'
            ? '<span class="pill pill-ok">Ready</span>'
            : t.readiness === 'unsupported_os'
              ? '<span class="pill">Skipped (COS)</span>'
              : '<span class="pill pill-warn">Scope/IAM Warning</span>';
        const notes = [...(t.missing_scopes || []), ...(t.missing_iam_roles || []), ...(t.skipped_reason ? [t.skipped_reason] : [])].join(' · ');
        return `<div><b>${esc(t.name)}</b> (${esc(t.zone)}) ${badge} ${notes ? `<span class="sub">${esc(notes)}</span>` : ''}</div>`;
      })
      .join('');
    return `<div class="banner">
      <div><b>Ops Agent Dry-Run Preview (${opsInstallPreview.target_count} VM(s), ${opsInstallPreview.collection_interval_seconds}s):</b></div>
      ${rows || '<div class="sub">No running targets found.</div>'}
      <div class="badges">
        ${opsInstallPreview.ready_count + opsInstallPreview.warning_count > 0 ? '<button class="btn btn-sm btn-warn" id="btn-confirm-install-ops">Confirm Install Ops Agent</button>' : ''}
        <button class="btn btn-sm" id="btn-dismiss-ops-install">Dismiss</button>
      </div>
    </div>`;
  }
  return `<div class="banner banner-ok">
    <div class="sec-hdr">
      <span><b>Ops Agent Rollout (${esc(opsInstallPreview.status)}):</b> installed=${opsInstallPreview.installed_count || 0}, skipped=${opsInstallPreview.skipped_count || 0}, failed=${opsInstallPreview.failed_count || 0}</span>
      <button class="btn btn-sm" id="btn-dismiss-ops-install">Dismiss</button>
    </div>
  </div>`;
}

function renderFleetTab() {
  const instances = state?.instances || [];
  const fleetTelList = state?.fleet_telemetry?.instances_metrics || [];
  const deletableNames = instances.filter(canDeleteVm).map((v) => v.name);
  const allChecked = deletableNames.length > 0 && deletableNames.every((n) => selectedVmNames.has(n));

  const rows = instances
    .map((vm) => {
      const deletable = canDeleteVm(vm);
      const checked = selectedVmNames.has(vm.name);
      const cmds = sshCommandsForVm(vm);
      const isDeleting = deletingVmNames.has(vm.name) || vm.status === 'STOPPING' || vm.status === 'TERMINATING';
      const isConfirmDel = !isDeleting && pendingDeleteName === vm.name;
      const ownershipPill = vm.managed_by_plugin
        ? '<span class="pill pill-ok">Managed</span>'
        : vm.is_spot || vm.provisioning_model === 'SPOT'
          ? '<span class="pill pill-info">Spot</span>'
          : '<span class="pill">Standard</span>';
      const floorPill = vm.floor ? ' <span class="pill pill-info">Floor</span>' : (vm.pinned ? ' <span class="pill">Pinned</span>' : '');
      const specLine = vm.vcpu ? `${vm.vcpu} vCPU / ${vm.ram_gb} GiB` : '—';
      const ageStr = vm.uptime_seconds != null ? `up ${formatDuration(vm.uptime_seconds)}` : '';
      const isaList = (vm.isa_features || []).slice(0, 4).join(', ');
      const ttlBadge = vm.floor ? 'always-on' : (vm.max_runtime_minutes ? `TTL ${vm.max_runtime_minutes}m` : 'watchdog');
      const sccacheStr = vm.sccache_nvme ? `sccache: ${vm.sccache_dir || '/mnt/sccache'}` : '';
      const tcStr = vm.rust_toolchain ? `rust ${vm.rust_toolchain}` : '';
      const saShort = vm.service_account ? String(vm.service_account).split('@')[0] : '';
      const scopeList = (vm.scopes || []).map((s) => String(s).toLowerCase());
      const missingMonScope = vm.scopes && vm.scopes.length > 0
        && !scopeList.some((s) => s.includes('cloud-platform') || s.includes('monitoring.write') || s.endsWith('/monitoring'));

      const vmTel = fleetTelList.find((m) => m.name === vm.name);
      const probe = opsLiveProbes[vm.name];
      const liveCpu = probe?.ok && probe.cpu_pct != null ? Number(probe.cpu_pct) : (vmTel?.summary?.cpu_cur != null ? Number(vmTel.summary.cpu_cur) : null);
      const liveMem = vmTel?.current_memory?.total_gib ? Number(vmTel.current_memory.used_pct) : (probe?.ok && probe.mem_total_gib ? Number(probe.mem_used_pct) : null);
      const liveLoad = probe?.ok && probe.load_1m != null ? Number(probe.load_1m) : (vmTel?.current_load_1m != null ? Number(vmTel.current_load_1m) : null);
      const liveStatParts = [];
      if (liveCpu != null) liveStatParts.push(`CPU <b>${liveCpu.toFixed(1)}%</b>`);
      if (liveMem != null) liveStatParts.push(`Mem <b>${liveMem.toFixed(1)}%</b>`);
      if (liveLoad != null) liveStatParts.push(`Load <b>${liveLoad.toFixed(2)}</b>`);

      return `<tr>
        <td data-col="chk">${deletable ? `<input type="checkbox" data-sel-vm="${esc(vm.name)}" ${checked ? 'checked' : ''} ${bulkDeleting || isDeleting ? 'disabled' : ''} />` : ''}</td>
        <td data-col="inst">
          <div><b>${esc(vm.name)}</b> ${ownershipPill}${floorPill}</div>
          <div class="sub">${esc(vm.zone)}${ageStr ? ` · ${esc(ageStr)}` : ''} · ${esc(ttlBadge)}</div>
          ${liveStatParts.length ? `<div class="sub" style="margin-top:2px;">${liveStatParts.join(' · ')}</div>` : ''}
          ${saShort ? `<div class="sub">SA: <code>${esc(saShort)}</code>${missingMonScope ? ' <span class="pill pill-warn">no monitoring scope</span>' : ''}</div>` : ''}
        </td>
        <td data-col="shape">
          <code>${esc(vm.machine_type)}</code> <span class="pill">${esc(archDisplay(vm.arch))}</span>
          <div class="sub">${esc(specLine)}${isaList ? ` · ${esc(isaList)}` : ''}</div>
          ${tcStr || sccacheStr ? `<div class="sub">${[tcStr, sccacheStr].filter(Boolean).map(esc).join(' · ')}</div>` : ''}
        </td>
        <td data-col="status"><span class="pill ${vm.status === 'RUNNING' ? 'pill-ok' : 'pill-warn'}">${esc(vm.status)}</span></td>
        <td data-col="ip">
          <div><code>${esc(vm.external_ip || 'IAP-only')}</code></div>
          <div class="badges" style="margin-top:4px;">
            <button class="copy-chip" data-copy="${esc(cmds.aliasCmd)}" data-copy-id="alias-${esc(vm.name)}" title="${esc(cmds.aliasCmd)}">${copiedKey === `alias-${vm.name}` ? 'Copied' : 'ssh alias'}</button>
            ${cmds.ipCmd ? `<button class="copy-chip" data-copy="${esc(cmds.ipCmd)}" data-copy-id="ip-${esc(vm.name)}" title="${esc(cmds.ipCmd)}">${copiedKey === `ip-${vm.name}` ? 'Copied' : 'ssh ip'}</button>` : ''}
            <button class="copy-chip" data-copy="${esc(cmds.gcloudCmd)}" data-copy-id="gc-${esc(vm.name)}" title="${esc(cmds.gcloudCmd)}">${copiedKey === `gc-${vm.name}` ? 'Copied' : 'gcloud'}</button>
          </div>
        </td>
        <td data-col="rate">${vm.hourly_usd != null ? `$${Number(vm.hourly_usd).toFixed(4)}/hr` : '—'}</td>
        <td data-col="actions">
          <div class="badges">
            <button class="btn btn-sm" data-open-ssh="${esc(vm.name)}" data-ssh-zone="${esc(vm.zone)}" data-ssh-ip="${esc(vm.external_ip || '')}">SSH / SSHD</button>
            <button class="btn btn-sm" data-observe-vm="${esc(vm.name)}">Observe</button>
            ${
              deletable
                ? isDeleting
                  ? '<span class="pill pill-warn">Deleting...</span>'
                  : isConfirmDel
                    ? `<button class="btn btn-sm btn-danger" data-confirm-del="${esc(vm.name)}" data-del-zone="${esc(vm.zone)}" ${busy ? 'disabled' : ''}>Confirm Delete?</button>
                       <button class="btn btn-sm" data-cancel-del="1" ${busy ? 'disabled' : ''}>Cancel</button>`
                    : `<button class="btn btn-sm btn-danger" data-ask-del="${esc(vm.name)}" ${busy ? 'disabled' : ''}>Delete</button>`
                : '<span class="pill">Protected</span>'
            }
          </div>
        </td>
      </tr>`;
    })
    .join('');

  return `
    <div class="sec">
      <div class="sec-hdr">
        <div class="badges">
          <button class="btn btn-sm btn-primary" id="btn-fleet-new-vm" ${busy ? 'disabled' : ''}>+ New Spot VM</button>
          <button class="btn btn-sm" id="btn-sync-ssh-all" ${busy ? 'disabled' : ''}>Sync ~/.ssh/config</button>
          <button class="btn btn-sm" id="btn-open-fleet-sshd" ${busy ? 'disabled' : ''}>Configure SSHD (Fleet)</button>
          <button class="btn btn-sm" id="btn-sweep-disks" ${busy ? 'disabled' : ''}>Sweep Orphan Disks</button>
          <button class="btn btn-sm" id="btn-sync-registry" ${busy ? 'disabled' : ''}>Sync hosts.json</button>
        </div>
        <button class="btn btn-sm" id="btn-refresh-vms" ${busy ? 'disabled' : ''}>${busy ? 'Working...' : 'Refresh VMs'}</button>
      </div>
      ${
        selectedVmNames.size > 0
          ? `<div class="bulk-bar">
              <span><b>${selectedVmNames.size}</b> Spot VM(s) selected</span>
              <div class="badges">
                ${
                  bulkDeleting
                    ? `<button class="btn btn-sm btn-danger" id="btn-confirm-bulk-del" disabled>Deleting ${deletingVmNames.size || selectedVmNames.size} VM(s)...</button>
                       <button class="btn btn-sm" id="btn-cancel-bulk-del" disabled>Cancel</button>`
                    : pendingBulkDelete
                      ? `<button class="btn btn-sm btn-danger" id="btn-confirm-bulk-del" ${busy ? 'disabled' : ''}>Confirm Delete ${selectedVmNames.size} VMs?</button>
                         <button class="btn btn-sm" id="btn-cancel-bulk-del" ${busy ? 'disabled' : ''}>Cancel</button>`
                      : `<button class="btn btn-sm btn-danger" id="btn-ask-bulk-del" ${busy ? 'disabled' : ''}>Delete Selected (${selectedVmNames.size})</button>`
                }
              </div>
            </div>`
          : ''
      }
      <div class="table-scroll table-scroll-cards">
        <table class="fleet-table">
          <thead>
            <tr>
              <th><input type="checkbox" id="chk-select-all-vms" ${allChecked ? 'checked' : ''} title="Select all deletable VMs" /></th>
              <th>Instance</th>
              <th>Shape &amp; Arch</th>
              <th>Status</th>
              <th>IP &amp; Quick Copy SSH</th>
              <th>Est. Rate</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>${rows || '<tr><td colspan="7" class="sub">No instances found. Click + New Spot VM or switch to Spot Finder.</td></tr>'}</tbody>
        </table>
      </div>
      ${
        diskSweepPreview
          ? `<div class="banner">
              <div class="sec-hdr">
                <span><b>Orphan Disks (${diskSweepPreview.count}):</b> ${esc((diskSweepPreview.orphan_disks || []).map((d) => `${d.name} (${d.size_gb}GB)`).join(', ') || 'none')}</span>
                <div class="badges">
                  ${diskSweepPreview.count > 0 && !diskSweepPreview.confirm ? '<button class="btn btn-sm btn-danger" id="btn-sweep-confirm">Delete Listed Orphan Disks</button>' : ''}
                  <button class="btn btn-sm" id="btn-dismiss-sweep">Dismiss</button>
                </div>
              </div>
            </div>`
          : ''
      }
      ${activeTab === 'fleet' ? renderOpsInstallBanner() : ''}
    </div>
  `;
}

function renderSshModal() {
  if (!sshModal) return '';
  const isFleet = sshModal.target === 'all';
  const info = sshModal.sshInfo;
  const sshdRes = sshModal.sshdPreview;
  const title = isFleet ? 'Configure Native SSH & SSHD (Fleet)' : `SSH & Dynamic SSHD — ${sshModal.target}`;

  const cmdBoxes = [];
  if (!isFleet && info) {
    cmdBoxes.push({ label: 'Alias (via ~/.ssh/config)', cmd: info.connect_command, id: 'm-alias' });
    if (info.direct_ssh_command) {
      cmdBoxes.push({ label: 'Direct Native SSH', cmd: info.direct_ssh_command, id: 'm-direct' });
    }
    if (info.gcloud_ssh_command) {
      cmdBoxes.push({ label: 'gcloud compute ssh', cmd: info.gcloud_ssh_command, id: 'm-gcloud' });
    }
  } else if (!isFleet) {
    const vm = (state?.instances || []).find((v) => v.name === sshModal.target);
    if (vm) {
      const cmds = sshCommandsForVm(vm);
      cmdBoxes.push({ label: 'Alias', cmd: cmds.aliasCmd, id: 'm-alias' });
      if (cmds.ipCmd) cmdBoxes.push({ label: 'Direct IP', cmd: cmds.ipCmd, id: 'm-ip' });
      cmdBoxes.push({ label: 'gcloud compute ssh', cmd: cmds.gcloudCmd, id: 'm-gcloud' });
    }
  }

  return `
    <div class="modal-backdrop">
      <div class="modal">
        <div class="sec-hdr">
          <b>${esc(title)}</b>
          <button class="btn btn-sm" id="btn-close-ssh-modal">Close</button>
        </div>
        ${
          cmdBoxes.length
            ? `<div class="sec" style="gap:6px;">
                ${cmdBoxes
                  .map(
                    (b) => `<div>
                      <div class="sub" style="margin-bottom:2px;">${esc(b.label)}</div>
                      <div class="copy-row">
                        <code>${esc(b.cmd)}</code>
                        <button class="btn btn-sm" data-copy="${esc(b.cmd)}" data-copy-id="${esc(b.id)}">${copiedKey === b.id ? 'Copied' : 'Copy'}</button>
                      </div>
                    </div>`
                  )
                  .join('')}
              </div>`
            : ''
        }
        ${
          !isFleet
            ? `<div class="badges">
                <button class="btn btn-sm" id="btn-write-ssh-config">Write to ~/.ssh/config</button>
                <button class="btn btn-sm" id="btn-verify-ssh">Verify SSH</button>
                ${info?.written_to ? `<span class="pill pill-ok">Written: ${esc(info.written_to)}</span>` : ''}
                ${info?.verify ? `<span class="pill ${info.verify.ok ? 'pill-ok' : 'pill-err'}">${info.verify.ok ? `Verified (${esc(info.verify.auth_method)})` : 'Verify Failed'}</span>` : ''}
              </div>
              ${info?.ssh_config ? `<pre class="code">${esc(info.ssh_config)}</pre>` : ''}
              ${info?.verify && (info.verify.stdout || info.verify.stderr) ? `<pre class="code">${esc(info.verify.stdout || info.verify.stderr)}</pre>` : ''}`
            : ''
        }
        <hr style="border:0;border-top:1px solid var(--bd);width:100%;margin:2px 0;" />
        <div><b>Dynamic Remote SSHD Config</b> <span class="sub">(/etc/ssh/sshd_config.d/99-spot-native.conf · validated with sshd -t)</span></div>
        <div class="badges">
          <label class="chk"><input type="checkbox" id="sd-pubkey" ${sshdDraft.pubkey_auth ? 'checked' : ''} /> PubkeyAuthentication</label>
          <label class="chk"><input type="checkbox" id="sd-tcp" ${sshdDraft.allow_tcp_forwarding ? 'checked' : ''} /> AllowTcpForwarding</label>
          <label class="chk"><input type="checkbox" id="sd-agent" ${sshdDraft.allow_agent_forwarding ? 'checked' : ''} /> AllowAgentForwarding</label>
          <label class="chk"><input type="checkbox" id="sd-local-keys" ${sshdDraft.include_local_keys ? 'checked' : ''} /> Push local ~/.ssh/*.pub</label>
          <label class="chk"><input type="checkbox" id="sd-sync-local" ${sshdDraft.sync_local_ssh_config ? 'checked' : ''} /> Sync ~/.ssh/config</label>
          <label class="chk"><input type="checkbox" id="sd-oslogin" ${sshdDraft.disable_oslogin ? 'checked' : ''} /> Disable OS Login</label>
        </div>
        <div class="form-grid">
          <label>GatewayPorts<select id="sd-gw"><option value="clientspecified" ${sshdDraft.gateway_ports === 'clientspecified' ? 'selected' : ''}>clientspecified</option><option value="yes" ${sshdDraft.gateway_ports === 'yes' ? 'selected' : ''}>yes</option><option value="no" ${sshdDraft.gateway_ports === 'no' ? 'selected' : ''}>no</option></select></label>
          <label>ClientAliveInterval (s)<input id="sd-alive" type="number" value="${esc(sshdDraft.client_alive_interval)}" /></label>
          <label>MaxSessions<input id="sd-sessions" type="number" value="${esc(sshdDraft.max_sessions)}" /></label>
          <label>Port<input id="sd-port" type="number" value="${esc(sshdDraft.port)}" /></label>
        </div>
        <div class="form-grid">
          <label>Extra Public Keys (one per line)<textarea id="sd-extra-keys" class="input-area" placeholder="ssh-ed25519 AAAA...">${esc(sshdDraft.extra_public_keys)}</textarea></label>
          <label>Custom sshd_config.d Directives<textarea id="sd-custom-lines" class="input-area" placeholder="X11Forwarding yes&#10;ClientAliveCountMax 10">${esc(sshdDraft.custom_lines)}</textarea></label>
        </div>
        <div class="badges">
          <button class="btn btn-sm" id="btn-preview-sshd">Preview 99-spot-native.conf</button>
          <button class="btn btn-sm btn-primary" id="btn-apply-sshd">Apply &amp; Reload sshd</button>
        </div>
        ${
          sshdRes
            ? `<div class="banner ${sshdRes.status === 'partial_failure' ? 'banner-err' : 'banner-ok'}">
                <div><b>SSHD ${esc(sshdRes.status)}:</b> ${sshdRes.public_key_count ?? 0} key(s) · ${sshdRes.configured_count != null ? `configured=${sshdRes.configured_count}, skipped=${sshdRes.skipped_count || 0}, failed=${sshdRes.failed_count || 0}` : `${sshdRes.target_count || 0} target(s)`}</div>
                ${sshdRes.dropin_content ? `<pre class="code">${esc(sshdRes.dropin_content)}</pre>` : ''}
              </div>`
            : ''
        }
      </div>
    </div>
  `;
}

function renderLaunchModal() {
  if (!launchModalOpen) return '';
  const osList = state?.os_presets || [{ id: 'ubuntu-2404-lts', label: 'Ubuntu 24.04 LTS' }];
  const regions = state?.regions || [];
  const bundles = Object.keys(state?.package_presets || { base: {}, 'rust-dev': {}, 'python-ml': {}, 'docker-host': {} });

  return `
    <div class="modal-backdrop">
      <div class="modal">
        <div class="sec-hdr">
          <b>Launch Spot VM</b>
          <button class="btn btn-sm" id="btn-close-launch-modal">Close</button>
        </div>
        <div class="form-grid">
          <label>Instance Name<input id="ql-name" value="${esc(launchDraft.name)}" /></label>
          <label>Machine Type<input id="ql-machine" value="${esc(launchDraft.machine_type)}" /></label>
          <label>Region<select id="ql-region">${regions.map((r) => `<option value="${esc(r.region)}" ${launchDraft.region === r.region ? 'selected' : ''}>${esc(r.region)} (${esc(r.location)})</option>`).join('')}</select></label>
          <label>OS Image<select id="ql-os">${osList.map((o) => `<option value="${esc(o.id)}" ${launchDraft.os_preset === o.id ? 'selected' : ''}>${esc(o.label)}</option>`).join('')}</select></label>
          <label>Disk Size (GB)<input id="ql-disk" type="number" value="${esc(launchDraft.disk_gb)}" /></label>
          <label>Disk Type<select id="ql-disk-type">${['hyperdisk-balanced', 'pd-balanced', 'pd-ssd', 'pd-standard'].map((dt) => `<option value="${dt}" ${launchDraft.disk_type === dt ? 'selected' : ''}>${dt}</option>`).join('')}</select></label>
          <label>Idle Watchdog (min)<input id="ql-idle" type="number" value="${esc(launchDraft.idle_shutdown_minutes ?? '')}" placeholder="30" /></label>
          <label>Max TTL (0 = Watchdog)<input id="ql-ttl" type="number" value="${esc(launchDraft.max_runtime_minutes)}" /></label>
        </div>
        <div class="badges">
          <label class="chk" title="Always-on floor host exempt from idle shutdown, TTL, and scale-down culls"><input type="checkbox" id="ql-floor" ${launchDraft.floor ? 'checked' : ''} /> Floor Host (always-on)</label>
          <label class="chk"><input type="checkbox" id="ql-ops" ${launchDraft.install_ops_agent ? 'checked' : ''} /> Install Ops Agent (120s)</label>
          <label class="chk"><input type="checkbox" id="ql-sshd" ${launchDraft.configure_native_sshd ? 'checked' : ''} /> Configure Native SSHD</label>
          <label class="chk" title="Attach a local NVMe SSD (or auto-deleted scratch disk fallback), format & mount at /mnt/sccache every boot, and configure SCCACHE_DIR + hosts.json"><input type="checkbox" id="ql-sccache-nvme" ${launchDraft.sccache_nvme ? 'checked' : ''} /> NVMe sccache (/mnt/sccache)</label>
        </div>
        ${
          launchDraft.sccache_nvme
            ? `<div class="form-grid">
                <label>sccache Mount Dir<input id="ql-sccache-dir" value="${esc(launchDraft.sccache_dir)}" placeholder="/mnt/sccache" /></label>
                <label>GCS L2 Bucket (optional)<input id="ql-sccache-gcs" value="${esc(launchDraft.sccache_gcs_bucket)}" placeholder="my-sccache-bucket" /></label>
              </div>`
            : ''
        }
        <details class="adv" id="ql-adv-details" ${launchAdvOpen ? 'open' : ''}>
          <summary>Advanced Options (Packages, Custom SSHD, Keys, Network, Requirements, GitHub Runner)</summary>
          <div class="sec" style="margin-top:8px;">
            <div class="badges">
              <span class="sub">Packages:</span>
              ${bundles.map((b) => `<label class="chk"><input type="checkbox" data-ql-bundle="${esc(b)}" ${launchDraft.package_bundles.includes(b) ? 'checked' : ''} /> ${esc(b)}</label>`).join('')}
            </div>
            <div class="form-grid">
              <label>Extra Packages (comma)<input id="ql-pkgs" value="${esc(launchDraft.packages)}" placeholder="htop, ripgrep" /></label>
              <label>Service Account<input id="ql-sa" value="${esc(launchDraft.service_account)}" placeholder="default" /></label>
              <label>Network Tier<select id="ql-net"><option value="STANDARD" ${launchDraft.network_tier === 'STANDARD' ? 'selected' : ''}>STANDARD</option><option value="PREMIUM" ${launchDraft.network_tier === 'PREMIUM' ? 'selected' : ''}>PREMIUM</option></select></label>
              <label>Access Mode<select id="ql-access"><option value="external" ${launchDraft.access_mode === 'external' ? 'selected' : ''}>External IP (SSH)</option><option value="iap" ${launchDraft.access_mode === 'iap' ? 'selected' : ''}>IAP Tunnel</option></select></label>
              <label>SSH Alias Prefix<input id="ql-prefix" value="${esc(launchDraft.ssh_alias_prefix)}" /></label>
            </div>
            <div class="form-grid">
              <label>Custom sshd_config.d Lines<textarea id="ql-sshd-lines" class="input-area" placeholder="AllowTcpForwarding yes">${esc(launchDraft.custom_sshd_lines)}</textarea></label>
              <label>Extra SSH Public Keys<textarea id="ql-extra-keys" class="input-area" placeholder="ssh-ed25519 AAAA...">${esc(launchDraft.extra_ssh_keys)}</textarea></label>
            </div>
            <div class="badges">
              <label class="chk"><input type="checkbox" id="ql-use-req" ${launchDraft.use_requirements ? 'checked' : ''} /> Auto-Pick by Requirements</label>
              <label class="chk"><input type="checkbox" id="ql-gh-en" ${launchDraft.gh_enabled ? 'checked' : ''} /> GitHub Runner (Cloud-Init)</label>
            </div>
            ${
              launchDraft.use_requirements
                ? `<div class="form-grid">
                    <label>Req Arch<select id="ql-req-arch"><option value="x86_64" ${launchDraft.req_arch === 'x86_64' ? 'selected' : ''}>AMD64 (x86_64)</option><option value="arm64" ${launchDraft.req_arch === 'arm64' ? 'selected' : ''}>ARM64</option><option value="all" ${launchDraft.req_arch === 'all' ? 'selected' : ''}>All</option></select></label>
                    <label>Required ISA<input id="ql-req-isa" value="${esc(launchDraft.req_isa)}" /></label>
                    <label>Host Min vCPU<input id="ql-req-vcpu" type="number" value="${esc(launchDraft.req_min_vcpu)}" /></label>
                    <label>Host Min RAM (GiB)<input id="ql-req-ram" type="number" value="${esc(launchDraft.req_min_ram_gb)}" /></label>
                    <label>Runner Min vCPU<input id="ql-req-rvcpu" type="number" value="${esc(launchDraft.req_runner_vcpu)}" /></label>
                    <label>Runner Min RAM (GiB)<input id="ql-req-rram" type="number" value="${esc(launchDraft.req_runner_ram_gb)}" /></label>
                    <label class="chk"><input type="checkbox" id="ql-req-auto" ${launchDraft.req_auto_shape ? 'checked' : ''} /> Auto-Select Shape</label>
                  </div>`
                : ''
            }
            ${
              launchDraft.gh_enabled
                ? `<div class="form-grid">
                    <label>GitHub Target<input id="ql-gh-target" value="${esc(launchDraft.gh_target)}" placeholder="owner/repo" /></label>
                    <label>Runner Count<input id="ql-gh-count" value="${esc(launchDraft.gh_runner_count)}" /></label>
                    <label>Runner Labels<input id="ql-gh-labels" value="${esc(launchDraft.gh_labels)}" /></label>
                    <label>Secret Manager Token<input id="ql-gh-secret" value="${esc(launchDraft.gh_secret)}" /></label>
                    <label class="chk"><input type="checkbox" id="ql-gh-eph" ${launchDraft.gh_ephemeral ? 'checked' : ''} /> Ephemeral</label>
                  </div>`
                : ''
            }
          </div>
        </details>
        <div class="badges">
          <button class="btn btn-primary" id="btn-ql-launch-now">Launch Now</button>
          <button class="btn" id="btn-ql-preview">Preview gcloud</button>
        </div>
        ${
          launchPreview
            ? `<div class="banner">
                <div><b>${launchPreview.status === 'created' ? 'Launched' : 'Dry-Run'}:</b> <code>${esc(launchPreview.instance?.machine_type)}</code> in <code>${esc(launchPreview.instance?.zone)}</code> — Est. <b>$${Number(launchPreview.instance?.hourly_usd || 0).toFixed(4)}/hr</b></div>
                <pre class="code">${esc(launchPreview.command_preview)}</pre>
              </div>`
            : ''
        }
      </div>
    </div>
  `;
}

function renderFleetChartSvg(chartId, title, instancesMetrics, getSeries, getVal, unit, fixedMaxY = null, getLegendDetail = null) {
  const w = 380;
  const h = 110;
  const padL = 4;
  const padR = 4;
  const padT = 4;
  const padB = 4;
  const innerW = w - padL - padR;
  const innerH = h - padT - padB;

  const nonEmpty = (instancesMetrics || []).filter((vm) => (getSeries(vm) || []).length > 0);
  if (nonEmpty.length === 0) {
    return `<div class="chart-card">
      <div class="chart-hdr"><b>${esc(title)}</b><span class="sub">no samples yet</span></div>
      <div class="sub" style="padding:32px 0;text-align:center;">Waiting for Cloud Monitoring points (use Live Probe for immediate SSH stats)...</div>
    </div>`;
  }

  let maxVal = fixedMaxY !== null ? fixedMaxY : 0;
  const allVals = [];
  let minTs = Infinity;
  let maxTs = -Infinity;
  nonEmpty.forEach((vm) => {
    getSeries(vm).forEach((p, idx) => {
      const v = Number(getVal(p) || 0);
      allVals.push(v);
      if (fixedMaxY === null && v > maxVal) maxVal = v;
      const ms = parseIsoMs(p.end_time);
      const tVal = Number.isFinite(ms) ? ms : idx * 10000;
      if (tVal < minTs) minTs = tVal;
      if (tVal > maxTs) maxTs = tVal;
    });
  });
  if (fixedMaxY === null) maxVal = maxVal <= 0 ? 1 : maxVal * 1.15;
  if (!Number.isFinite(minTs) || !Number.isFinite(maxTs)) {
    minTs = 0;
    maxTs = 0;
  }

  const curVals = nonEmpty.map((vm) => {
    const pts = getSeries(vm);
    return Number(getVal(pts[pts.length - 1]) || 0);
  });
  const avgAll = allVals.length ? allVals.reduce((a, b) => a + b, 0) / allVals.length : 0;
  const peakAll = allVals.length ? Math.max(...allVals) : 0;
  const curAvg = curVals.length ? curVals.reduce((a, b) => a + b, 0) / curVals.length : 0;
  const fmt = (n) => Number(n).toFixed(maxVal >= 10 ? 1 : 2);

  const gridLines = [0, 0.5, 1]
    .map((frac) => {
      const y = padT + innerH * (1 - frac);
      return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="#243452" stroke-dasharray="2,2" />`;
    })
    .join('');

  const yLabels = [1, 0.5, 0]
    .map((frac) => `<span>${(maxVal * frac).toFixed(maxVal >= 10 ? 0 : 1)}</span>`)
    .join('');

  const spanMs = maxTs - minTs;
  const fmtAxisTime = (ms) => {
    if (!ms) return '';
    const iso = new Date(ms).toISOString();
    return spanMs > 3600 * 1000 ? formatTimeHHMM(iso) : formatTimeHHMMSS(iso);
  };
  const xTicksHtml = spanMs > 0
    ? `<span>${esc(fmtAxisTime(minTs))}</span><span>${esc(fmtAxisTime(minTs + spanMs / 2))}</span><span>${esc(fmtAxisTime(maxTs))}</span>`
    : `<span></span><span>${esc(fmtAxisTime(minTs))}</span><span></span>`;

  const xForTs = (ms) => (spanMs > 0 ? padL + ((ms - minTs) / spanMs) * innerW : padL + innerW / 2);
  const yFor = (val) => padT + innerH - Math.min(1, Math.max(0, val / maxVal)) * innerH;

  const seriesData = [];
  const lines = nonEmpty
    .map((vm, idx) => {
      const color = PALETTE[idx % PALETTE.length];
      const pts = getSeries(vm);
      const mappedPts = pts.map((p, i) => {
        const ms = parseIsoMs(p.end_time);
        const ts = Number.isFinite(ms) ? ms : minTs + i * 10000;
        const v = Number(getVal(p) || 0);
        return {
          ts,
          t: formatTimeHHMMSS(p.end_time) || fmtAxisTime(ts),
          v,
          extra: getLegendDetail ? getLegendDetail(p, fmt) : '',
        };
      });
      const coords = mappedPts.map((p) => `${xForTs(p.ts).toFixed(1)},${yFor(p.v).toFixed(1)}`).join(' ');
      seriesData.push({
        name: vm.name,
        color,
        points: mappedPts,
      });
      return `<polyline fill="none" stroke="${color}" stroke-width="1.8" points="${coords}" />`;
    })
    .join('');

  chartDataRegistry[chartId] = { unit, fmtDecimals: maxVal >= 10 ? 1 : 2, seriesData, padL, innerW, w, minTs, maxTs };

  const legend = nonEmpty
    .map((vm, idx) => {
      const color = PALETTE[idx % PALETTE.length];
      const pts = getSeries(vm);
      const lastPt = pts[pts.length - 1];
      const last = fmt(getVal(lastPt) || 0);
      const detail = getLegendDetail ? getLegendDetail(lastPt, fmt) : '';
      return `<span><span style="color:${color}">&#9632;</span> ${esc(vm.name)}: <b>${last}${esc(unit)}</b>${detail ? ` <span class="sub">(${esc(detail)})</span>` : ''}</span>`;
    })
    .join('');

  return `<div class="chart-card">
    <div class="chart-hdr">
      <b>${esc(title)}</b>
      <span class="sub">cur <b>${fmt(curAvg)}${esc(unit)}</b> · avg ${fmt(avgAll)} · peak ${fmt(peakAll)}</span>
    </div>
    <div class="chart-body">
      <div class="chart-yaxis">${yLabels}</div>
      <div class="chart-wrap">
        <svg class="chart-svg" data-chart-id="${esc(chartId)}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
          ${gridLines}${lines}
          <line class="chart-xline" x1="-10" y1="${padT}" x2="-10" y2="${padT + innerH}" stroke="#38bdf8" stroke-width="1" stroke-dasharray="2,2" />
        </svg>
        <div class="chart-tooltip" id="tip-${esc(chartId)}"></div>
      </div>
    </div>
    <div class="chart-xaxis">${xTicksHtml}</div>
    <div class="chart-legend">${legend}</div>
  </div>`;
}

function barColor(pct) {
  if (pct >= 85) return '#ef4444';
  if (pct >= 70) return '#f59e0b';
  return '#38bdf8';
}

function renderVerticalBar(label, pct, subLabel, dimmed = false, dimmedLabel = 'N/A') {
  const clamped = Math.max(0, Math.min(100, Number(pct || 0)));
  const color = dimmed ? '#475569' : barColor(clamped);
  const h = dimmed ? 4 : Math.max(4, Math.round(clamped));
  return `<div class="vbar-col">
    <div class="vbar-pct ${dimmed ? 'vbar-pct-dim' : ''}">${dimmed ? esc(dimmedLabel) : `${clamped.toFixed(1)}%`}</div>
    <div class="vbar-track"><div class="vbar-fill" style="height:${h}%;background:${color};"></div></div>
    <div class="vbar-label">${esc(label)}</div>
    <div class="vbar-sub">${esc(subLabel)}</div>
  </div>`;
}

function mergeVmMetricsWithLiveFallback(rawMetricsList) {
  const byName = new Map();
  const instances = state?.instances || [];

  (rawMetricsList || []).forEach((vm) => {
    if (vm?.name) byName.set(vm.name, { ...vm });
  });

  instances.forEach((inst) => {
    if (inst.status === 'RUNNING' && !byName.has(inst.name)) {
      byName.set(inst.name, {
        id: inst.id || inst.name,
        name: inst.name,
        zone: inst.zone || '',
        machine_type: inst.machine_type || '',
        arch: inst.arch || 'unknown',
        vcpu: inst.vcpu,
        ram_gb: inst.ram_gb,
        hourly_usd: inst.hourly_usd,
        external_ip: inst.external_ip,
        provisioning_model: inst.provisioning_model,
        managed_by_plugin: inst.managed_by_plugin,
        uptime_seconds: inst.uptime_seconds,
        metrics_source: 'live_probe',
        resolution_seconds: opsRefreshSeconds || 5,
        cpu_series: [],
        cpu_breakdown: {},
        load_series: [],
        current_load_1m: null,
        memory_series: [],
        disk_io_series: [],
        disk_iops_series: [],
        network_series: [],
        current_memory: { used_pct: 0, used_gib: 0, cached_gib: 0, total_gib: 0 },
        current_swap: { enabled: false, used_pct: 0, used_gib: 0, total_gib: 0 },
        filesystems: [],
        summary: {},
      });
    }
  });

  Object.entries(opsLiveProbes).forEach(([vmName, probe]) => {
    if (!byName.has(vmName)) {
      byName.set(vmName, {
        id: vmName,
        name: vmName,
        zone: probe?.zone || '',
        machine_type: '',
        arch: 'unknown',
        metrics_source: 'live_probe',
        resolution_seconds: opsRefreshSeconds || 5,
        cpu_series: [],
        cpu_breakdown: {},
        load_series: [],
        current_load_1m: null,
        memory_series: [],
        disk_io_series: [],
        disk_iops_series: [],
        network_series: [],
        current_memory: { used_pct: 0, used_gib: 0, cached_gib: 0, total_gib: 0 },
        current_swap: { enabled: false, used_pct: 0, used_gib: 0, total_gib: 0 },
        filesystems: [],
        summary: {},
      });
    }
  });

  return Array.from(byName.values())
    .sort((a, b) => String(a.name).localeCompare(String(b.name)))
    .map((vm) => {
      const probe = opsLiveProbes[vm.name];
      const hist = probeHistoryByVm[vm.name] || [];
      const instRec = instances.find((i) => i.name === vm.name) || {};
      const enriched = {
        ...vm,
        vcpu: vm.vcpu ?? instRec.vcpu ?? probe?.nproc,
        ram_gb: vm.ram_gb ?? instRec.ram_gb ?? probe?.mem_total_gib,
        external_ip: vm.external_ip ?? instRec.external_ip,
        provisioning_model: vm.provisioning_model ?? instRec.provisioning_model,
      };
      if ((!enriched.cpu_series || !enriched.cpu_series.length) && hist.some((h) => h.cpu_pct != null)) {
        enriched.cpu_series = hist.filter((h) => h.cpu_pct != null).map((h) => ({ end_time: h.end_time, cpu_pct: h.cpu_pct }));
      }
      if ((!enriched.memory_series || !enriched.memory_series.length) && hist.some((h) => h.used_pct != null)) {
        enriched.memory_series = hist.filter((h) => h.used_pct != null).map((h) => ({ end_time: h.end_time, used_pct: h.used_pct }));
      }
      if ((!enriched.load_series || !enriched.load_series.length) && hist.some((h) => h.load_1m != null)) {
        enriched.load_series = hist.filter((h) => h.load_1m != null).map((h) => ({ end_time: h.end_time, load_1m: h.load_1m }));
      }
      if (probe?.ok) {
        if ((!enriched.current_memory || !enriched.current_memory.total_gib) && probe.mem_total_gib > 0) {
          enriched.current_memory = {
            used_pct: probe.mem_used_pct || 0,
            used_gib: probe.mem_used_gib || 0,
            cached_gib: 0,
            total_gib: probe.mem_total_gib || 0,
          };
        }
        if (enriched.current_load_1m == null && probe.load_1m != null) {
          enriched.current_load_1m = probe.load_1m;
        }
        if ((!enriched.filesystems || !enriched.filesystems.length) && Array.isArray(probe.disks) && probe.disks.length) {
          enriched.filesystems = probe.disks.map((d) => ({
            device: d.mount || d.filesystem,
            used_pct: d.used_pct || 0,
            used_gb: d.used_gb || 0,
            total_gb: d.total_gb || 0,
          }));
        }
        if ((!enriched.cpu_breakdown || enriched.cpu_breakdown.user_pct == null) && probe.cpu_breakdown) {
          enriched.cpu_breakdown = probe.cpu_breakdown;
        }
      }
      return enriched;
    });
}

function renderObservabilityTab() {
  const fleetTel = state?.fleet_telemetry || {};
  const allVmsMetrics = mergeVmMetricsWithLiveFallback(fleetTel.instances_metrics || []);
  const filteredMetrics = opsVmFilter === 'all' ? allVmsMetrics : allVmsMetrics.filter((v) => v.name === opsVmFilter);
  const anyMissingOpsAgent = allVmsMetrics.some((vm) => vm.metrics_source !== 'ops_agent');

  const filterPills = allVmsMetrics.length
    ? `<div class="badges">
        <button class="pill pill-btn ${opsVmFilter === 'all' ? 'pill-btn-active' : ''}" data-ops-filter="all">All VMs (${allVmsMetrics.length})</button>
        ${allVmsMetrics
          .map(
            (vm, idx) =>
              `<button class="pill pill-btn ${opsVmFilter === vm.name ? 'pill-btn-active' : ''}" data-ops-filter="${esc(vm.name)}"><span style="color:${PALETTE[idx % PALETTE.length]}">&#9632;</span> ${esc(vm.name)}</button>`
          )
          .join('')}
      </div>`
    : '';

  const vmCards = filteredMetrics
    .map((vm) => {
      const vmRecord = (state?.instances || []).find((i) => i.name === vm.name);
      const probe = opsLiveProbes[vm.name];
      const curMem = vm.current_memory || {};
      const curSwap = vm.current_swap || {};
      const filesystems = vm.filesystems || [];
      const hasOps = vm.metrics_source === 'ops_agent';
      const isProbeOnly = vm.metrics_source === 'live_probe';
      const resSec = vm.resolution_seconds || (hasOps ? 10 : 60);
      const sourceBadge = hasOps
        ? `<span class="pill pill-ok">Ops Agent (${resSec}s)</span>`
        : isProbeOnly
          ? `<span class="pill pill-info">Live SSH (${resSec}s)</span>`
          : `<span class="pill pill-warn">Hypervisor (${resSec}s)</span>`;
      const provBadge = vm.provisioning_model
        ? `<span class="pill ${vm.provisioning_model === 'SPOT' ? 'pill-info' : ''}">${esc(vm.provisioning_model)}</span>`
        : '';
      const floorBadge = vmRecord?.floor ? '<span class="pill pill-info">Floor</span>' : (vmRecord?.pinned ? '<span class="pill">Pinned</span>' : '');

      const bd = (hasOps && vm.cpu_breakdown?.user_pct != null)
        ? vm.cpu_breakdown
        : (probe?.ok && probe.cpu_breakdown ? probe.cpu_breakdown : vm.cpu_breakdown || {});
      const sum = vm.summary || {};
      const cpuSeriesLast = (vm.cpu_series || []).length ? vm.cpu_series[vm.cpu_series.length - 1].cpu_pct : null;
      const cpuCurNum = probe?.ok && probe.cpu_pct != null ? Number(probe.cpu_pct) : (sum.cpu_cur != null ? Number(sum.cpu_cur) : cpuSeriesLast);
      const lastCpu = cpuCurNum != null ? `${cpuCurNum.toFixed(1)}%` : '—';
      const cpuSummaryExtra = sum.cpu_avg != null ? ` (avg ${Number(sum.cpu_avg).toFixed(1)}% · peak ${Number(sum.cpu_peak ?? sum.cpu_avg).toFixed(1)}%)` : '';
      const bdParts = [];
      if (bd.user_pct != null) bdParts.push(`u:${bd.user_pct}%`);
      if (bd.nice_pct) bdParts.push(`n:${bd.nice_pct}%`);
      if (bd.system_pct != null) bdParts.push(`s:${bd.system_pct}%`);
      if (bd.iowait_pct != null) bdParts.push(`io:${bd.iowait_pct}%`);
      if (bd.idle_pct != null) bdParts.push(`id:${bd.idle_pct}%`);
      const bdStr = bdParts.length ? ` [${bdParts.join(' ')}]` : '';

      const load1Val = probe?.ok && probe.load_1m != null ? Number(probe.load_1m) : (vm.current_load_1m != null ? Number(vm.current_load_1m) : null);
      const loadStr = load1Val != null
        ? (probe?.ok && probe.load_5m != null ? `${load1Val.toFixed(2)} / ${Number(probe.load_5m).toFixed(2)} / ${Number(probe.load_15m ?? 0).toFixed(2)}` : load1Val.toFixed(2))
        : '—';

      const lastNetPt = (vm.network_series || []).length ? vm.network_series[vm.network_series.length - 1] : null;
      const netStr = lastNetPt
        ? `RX ${lastNetPt.rx_mb_s.toFixed(2)} / TX ${lastNetPt.tx_mb_s.toFixed(2)} MB/s${sum.net_peak_mb_s != null ? ` (pk ${Number(sum.net_peak_mb_s).toFixed(2)})` : ''}`
        : '—';
      const lastIoPt = (vm.disk_io_series || []).length ? vm.disk_io_series[vm.disk_io_series.length - 1] : null;
      const lastIo = lastIoPt
        ? `R ${lastIoPt.read_mb_s.toFixed(2)} / W ${lastIoPt.write_mb_s.toFixed(2)} MB/s (tot ${lastIoPt.total_mb_s.toFixed(2)})${sum.disk_io_peak != null ? ` · pk ${Number(sum.disk_io_peak).toFixed(2)}` : ''}`
        : '—';
      const lastIopsPt = (vm.disk_iops_series || []).length ? vm.disk_iops_series[vm.disk_iops_series.length - 1] : null;
      const lastIops = lastIopsPt
        ? `R ${lastIopsPt.read_iops.toFixed(0)} / W ${lastIopsPt.write_iops.toFixed(0)} ops/s (tot ${lastIopsPt.total_iops.toFixed(0)})`
        : '—';

      const ageStr = vm.uptime_seconds != null ? `up ${formatDuration(vm.uptime_seconds)}` : '';
      const rateStr = vm.hourly_usd != null ? `$${Number(vm.hourly_usd).toFixed(4)}/hr` : '';
      const specMeta = vm.vcpu ? `${vm.vcpu} vCPU / ${vm.ram_gb} GiB` : '';
      const metaSub1 = [vm.zone, vm.machine_type, specMeta, vm.external_ip || 'IAP-only', ageStr, rateStr].filter(Boolean).join(' · ');
      const metaSub2 = [
        vmRecord?.rust_toolchain ? `rust ${vmRecord.rust_toolchain}` : '',
        vmRecord?.sccache_nvme ? `sccache: ${vmRecord.sccache_dir || '/mnt/sccache'}` : '',
        sum.mem_peak != null ? `Mem peak: ${Number(sum.mem_peak).toFixed(1)}%` : '',
      ].filter(Boolean).join(' · ');

      const vbars = [
        curMem.total_gib > 0
          ? renderVerticalBar('Memory', curMem.used_pct || 0, `${curMem.used_gib}/${curMem.total_gib} GiB${curMem.cached_gib ? ` (cache ${curMem.cached_gib})` : ''}`)
          : renderVerticalBar('Memory', 0, hasOps ? 'pending' : 'hypervisor only', true, 'N/A'),
        curSwap.enabled
          ? renderVerticalBar('Swap', curSwap.used_pct || 0, `${curSwap.used_gib}/${curSwap.total_gib} GiB`)
          : renderVerticalBar('Swap', 0, 'none', true, '0%'),
        ...filesystems.map((fs) => renderVerticalBar(String(fs.device || '').replace(/^\/dev\//, ''), fs.used_pct || 0, `${fs.used_gb}/${fs.total_gb} GB`)),
      ].join('');

      const probeHtml = probe
        ? `<div class="banner" style="background:var(--bg0);">
            <div class="sec-hdr">
              <b>Live SSH Probe (${esc(probe.auth_method || 'ssh')}${probe.probed_at ? ` · ${esc(formatTimeHHMMSS(probe.probed_at))}` : ''})</b>
              <span class="sub">${esc(probe.uptime_str || '')}${probe.cpu_pct != null ? ` · CPU ${probe.cpu_pct}%` : ''} · Load ${probe.load_1m ?? '—'} / ${probe.load_5m ?? '—'} / ${probe.load_15m ?? '—'} · ${probe.nproc || '?'} vCPU</span>
            </div>
            ${
              probe.ok
                ? `<div class="sub">Mem: ${probe.mem_used_gib}/${probe.mem_total_gib} GiB (${probe.mem_used_pct}%) · Disks: ${(probe.disks || []).map((d) => `${d.mount} ${d.used_gb}/${d.total_gb}G (${d.used_pct}%)`).join(', ')}</div>
                   <div class="table-scroll"><table><thead><tr><th>PID</th><th>Process</th><th>CPU %</th><th>Mem %</th><th>Elapsed</th></tr></thead><tbody>${(probe.top_processes || []).slice(0, 6).map((p) => `<tr><td>${p.pid}</td><td><code>${esc(p.command)}</code></td><td>${p.cpu_pct}%</td><td>${p.mem_pct}%</td><td>${esc(p.elapsed)}</td></tr>`).join('') || '<tr><td colspan="5" class="sub">No active processes reported.</td></tr>'}</tbody></table></div>`
                : `<div class="sub" style="color:var(--err);">${esc(probe.error || 'Probe failed')}</div>`
            }
          </div>`
        : '';

      const vmLogs = opsLogsByVm[vm.name];
      const logsHtml = vmLogs
        ? `<div class="banner" style="background:var(--bg0);">
            <b>Serial &amp; Cloud Logging (${esc(vm.name)})</b>
            <pre class="code serial-tail">${esc((vmLogs.serial || []).join('\n') || 'No serial bootstrap markers.')}</pre>
            ${
              (vmLogs.logs || []).length
                ? `<div class="log-list">${vmLogs.logs.map((l) => `<div class="log-entry">
                    <div class="log-entry-hdr">
                      <span class="pill">${esc(l.severity)}</span>
                      <span>${esc(l.timestamp)}</span>
                      <code>${esc(l.log_name)}</code>
                    </div>
                    <div class="log-entry-msg">${esc(l.summary)}</div>
                  </div>`).join('')}</div>`
                : '<div class="sub">No Cloud Logging entries.</div>'
            }
          </div>`
        : '';

      const cmds = sshCommandsForVm(vmRecord || { name: vm.name, zone: vm.zone, external_ip: vm.external_ip });
      const isConfirmDel = pendingDeleteName === vm.name;

      return `<div class="vm-ops-card">
        <div class="sec-hdr">
          <div>
            <b>${esc(vm.name)}</b> ${sourceBadge} <span class="pill">${esc(archDisplay(vm.arch))}</span> ${provBadge} ${floorBadge}
            <div class="sub">${esc(metaSub1)}</div>
            ${metaSub2 ? `<div class="sub">${esc(metaSub2)}</div>` : ''}
          </div>
          <div class="badges">
            <button class="btn btn-sm" data-probe-vm="${esc(vm.name)}" data-probe-zone="${esc(vm.zone)}">Live Probe</button>
            <button class="btn btn-sm" data-logs-vm="${esc(vm.name)}" data-logs-zone="${esc(vm.zone)}">Logs &amp; Serial</button>
            <button class="btn btn-sm" data-copy="${esc(cmds.aliasCmd)}" data-copy-id="ops-ssh-${esc(vm.name)}">${copiedKey === `ops-ssh-${vm.name}` ? 'Copied' : 'Copy SSH'}</button>
            ${!hasOps ? `<button class="btn btn-sm btn-warn" data-install-ops-vm="${esc(vm.name)}" data-install-ops-zone="${esc(vm.zone)}">Ops Agent</button>` : ''}
            ${
              isConfirmDel
                ? `<button class="btn btn-sm btn-danger" data-confirm-del="${esc(vm.name)}" data-del-zone="${esc(vm.zone)}">Confirm?</button>`
                : `<button class="btn btn-sm btn-danger" data-ask-del="${esc(vm.name)}">Delete</button>`
            }
          </div>
        </div>
        <div class="stat-strip">
          <span>CPU: <b>${lastCpu}</b>${esc(cpuSummaryExtra)}${esc(bdStr)}</span>
          <span>Load: <b>${esc(loadStr)}</b></span>
          <span>Net: <b>${esc(netStr)}</b></span>
          <span>Disk I/O: <b>${esc(lastIo)}</b></span>
          <span>IOPS: <b>${esc(lastIops)}</b></span>
        </div>
        <div class="vbar-grid">${vbars}</div>
        ${probeHtml}
        ${logsHtml}
      </div>`;
    })
    .join('');

  return `
    <div class="sec">
      <div class="sec-hdr">
        <b>Observability (${filteredMetrics.length} Running VM(s) · ${opsWindowMinutes}m window)</b>
        <div class="badges">
          <select id="ops-window-select" title="Time window">
            ${[15, 30, 60, 180, 360].map((m) => `<option value="${m}" ${opsWindowMinutes === m ? 'selected' : ''}>Window: ${m >= 60 ? `${m / 60}h` : `${m}m`}</option>`).join('')}
          </select>
          <select id="ops-refresh-interval" title="Auto-refresh interval">
            ${[0, 2, 5, 10, 15, 30].map((sec) => `<option value="${sec}" ${opsRefreshSeconds === sec ? 'selected' : ''}>${sec === 0 ? 'Auto: Off' : `Auto: ${sec}s`}</option>`).join('')}
          </select>
          <label class="chk" title="Include fast live SSH probe on every auto-refresh tick"><input type="checkbox" id="ops-live-probe-auto" ${opsLiveProbeAuto ? 'checked' : ''} /> Auto SSH Probe</label>
          <button class="btn btn-sm" id="btn-probe-all">Live Probe All (SSH)</button>
          ${anyMissingOpsAgent ? '<button class="btn btn-sm btn-warn" id="btn-install-ops-fleet">Install Ops Agent</button>' : ''}
          <button class="btn btn-sm" id="btn-refresh-ops">Refresh All</button>
        </div>
      </div>
      ${filterPills}
      ${activeTab === 'ops' ? renderOpsInstallBanner() : ''}
      <div class="chart-grid">
        ${renderFleetChartSvg('cpu', 'CPU Usage (%)', filteredMetrics, (v) => v.cpu_series, (p) => p.cpu_pct, '%', 100)}
        ${renderFleetChartSvg('mem', 'Memory Usage (%)', filteredMetrics, (v) => v.memory_series, (p) => p.used_pct, '%', 100)}
        ${renderFleetChartSvg('net', 'Network I/O (MB/s)', filteredMetrics, (v) => v.network_series, (p) => p.total_mb_s, ' MB/s', null, (p) => `RX ${Number(p.rx_mb_s || 0).toFixed(2)} / TX ${Number(p.tx_mb_s || 0).toFixed(2)}`)}
        ${renderFleetChartSvg('diskio', 'Disk I/O (MB/s)', filteredMetrics, (v) => v.disk_io_series, (p) => p.total_mb_s, ' MB/s', null, (p) => `R ${Number(p.read_mb_s || 0).toFixed(2)} / W ${Number(p.write_mb_s || 0).toFixed(2)}`)}
        ${renderFleetChartSvg('iops', 'Disk IOPS (ops/s)', filteredMetrics, (v) => v.disk_iops_series, (p) => p.total_iops, ' ops/s', null, (p) => `R ${Number(p.read_iops || 0).toFixed(0)} / W ${Number(p.write_iops || 0).toFixed(0)}`)}
        ${renderFleetChartSvg('load', 'Load Average (1m)', filteredMetrics, (v) => v.load_series, (p) => p.load_1m, '')}
      </div>
      <div class="fleet-ops-grid">${vmCards || '<div class="banner">No running instances loaded yet. Click Refresh All or Live Probe All (SSH).</div>'}</div>
    </div>
  `;
}

function renderSpotFinderTab() {
  const allRegions = state?.regions || [];
  const filteredRegions = allRegions.filter((r) => finderGeo === 'all' || r.geo_area === finderGeo);
  const deals = (state?.deals || []).filter((d) => {
    if (finderArch !== 'all' && d.arch !== finderArch) return false;
    if (finderGeo !== 'all' && d.geo_area !== finderGeo) return false;
    if (finderRegion && d.region !== finderRegion) return false;
    if (finderRam !== 'all' && d.ram_type !== finderRam) return false;
    if (Number(d.vcpu || 0) < finderMinVcpu) return false;
    if (finderIsa !== 'all' && !(d.isa_features || []).includes(finderIsa)) return false;
    if (finderQuery && !`${d.machine_type} ${d.region} ${d.cpu_family}`.toLowerCase().includes(finderQuery.toLowerCase())) return false;
    return true;
  });

  const rows = deals
    .slice(0, 35)
    .map(
      (d, idx) => {
        const qAvail = d.quota_headroom?.cpu_available;
        const qBadge =
          d.quota_fits === false
            ? ` <span class="pill pill-err" title="${esc(d.quota_headroom?.cpu_metric || 'CPUS')}: ${qAvail ?? 0} vCPU available">${qAvail != null ? `Limit ${qAvail} vCPU` : 'Quota'}</span>`
            : d.quota_fits === true
              ? ` <span class="pill pill-ok" title="${esc(d.quota_headroom?.cpu_metric || 'CPUS')}: ${qAvail ?? 'OK'} vCPU available">${qAvail != null ? `OK (${qAvail} vCPU)` : 'OK'}</span>`
              : '';
        return `<tr>
        <td>#${idx + 1}</td>
        <td><b>${esc(d.machine_type)}</b><div class="sub">${esc(d.cpu_family)} · ${(d.isa_features || []).slice(0, 4).join(', ')}</div></td>
        <td><span class="pill">${esc(archDisplay(d.arch))}</span> <span class="pill">${esc((d.ram_type || 'ddr4').toUpperCase())}</span></td>
        <td>${d.vcpu} vCPU / ${d.ram_gb} GiB</td>
        <td>${esc(d.region)}${qBadge}</td>
        <td><code>${esc(d.disk_type)}</code> (${d.disk_gb} GB)</td>
        <td><b>$${Number(d.total_hourly_usd).toFixed(4)}/hr</b><div class="sub">~$${(Number(d.total_hourly_usd) * 24).toFixed(2)}/day</div></td>
        <td>${Number(d.value_per_dollar).toFixed(0)}</td>
        <td><button class="btn btn-sm btn-primary" data-launch-deal="${esc(d.machine_type)}" data-launch-region="${esc(d.region)}" data-launch-disk="${esc(d.disk_type)}" data-launch-arch="${esc(d.arch)}">Launch</button></td>
      </tr>`;
      }
    )
    .join('');

  return `
    <div class="sec">
      <div class="sec-hdr">
        <div class="seg" role="group" aria-label="Architecture filter">
          <button class="seg-btn ${finderArch === 'all' ? 'seg-active' : ''}" data-finder-arch="all">All Arch</button>
          <button class="seg-btn ${finderArch === 'x86_64' ? 'seg-active' : ''}" data-finder-arch="x86_64">AMD64 (x86_64)</button>
          <button class="seg-btn ${finderArch === 'arm64' ? 'seg-active' : ''}" data-finder-arch="arm64">ARM64</button>
        </div>
        <div class="badges">
          ${dealsFetching ? '<span class="pill pill-info">Updating...</span>' : `<span class="sub">${deals.length} deal(s) · Catalog estimates (${finderCheckQuotas ? 'live GCP quotas checked' : 'quotas unchecked'})</span>`}
        </div>
      </div>
      <div class="cmd-bar">
        <input id="deal-search" placeholder="Search shape, region, or CPU..." value="${esc(finderQuery)}" />
        <select id="deal-geo">
          <option value="all" ${finderGeo === 'all' ? 'selected' : ''}>All Geo-Areas</option>
          <option value="north_america" ${finderGeo === 'north_america' ? 'selected' : ''}>North America</option>
          <option value="europe" ${finderGeo === 'europe' ? 'selected' : ''}>Europe</option>
          <option value="asia_pacific" ${finderGeo === 'asia_pacific' ? 'selected' : ''}>Asia Pacific</option>
          <option value="south_america" ${finderGeo === 'south_america' ? 'selected' : ''}>South America</option>
          <option value="middle_east" ${finderGeo === 'middle_east' ? 'selected' : ''}>Middle East</option>
        </select>
        <select id="deal-region">
          <option value="">All Regions</option>
          ${filteredRegions.map((r) => `<option value="${esc(r.region)}" ${finderRegion === r.region ? 'selected' : ''}>${esc(r.region)} (${esc(r.location)})</option>`).join('')}
        </select>
        <select id="deal-vcpu">
          ${[1, 2, 4, 8, 16, 32, 64].map((v) => `<option value="${v}" ${finderMinVcpu === v ? 'selected' : ''}>&ge; ${v} vCPU</option>`).join('')}
        </select>
        <select id="deal-isa">
          <option value="all" ${finderIsa === 'all' ? 'selected' : ''}>All ISA</option>
          <option value="avx512" ${finderIsa === 'avx512' ? 'selected' : ''}>AVX-512</option>
          <option value="no_avx512" ${finderIsa === 'no_avx512' ? 'selected' : ''}>No AVX-512</option>
          <option value="avx2" ${finderIsa === 'avx2' ? 'selected' : ''}>AVX2</option>
          <option value="sve2" ${finderIsa === 'sve2' ? 'selected' : ''}>Arm SVE2</option>
        </select>
        <select id="deal-ram">
          <option value="all" ${finderRam === 'all' ? 'selected' : ''}>All RAM</option>
          <option value="ddr5" ${finderRam === 'ddr5' ? 'selected' : ''}>DDR5</option>
          <option value="ddr4" ${finderRam === 'ddr4' ? 'selected' : ''}>DDR4</option>
        </select>
        <select id="deal-sort">
          <option value="value" ${finderSort === 'value' ? 'selected' : ''}>Best Value/$</option>
          <option value="cheapest" ${finderSort === 'cheapest' ? 'selected' : ''}>Cheapest $/hr</option>
          <option value="performance" ${finderSort === 'performance' ? 'selected' : ''}>Highest Perf</option>
        </select>
        <label class="chk" title="Query your GCP project's live regional vCPU and disk quota headroom (pricing is from the built-in Spot catalog)"><input type="checkbox" id="deal-quota" ${finderCheckQuotas ? 'checked' : ''} /> Check GCP Quotas</label>
      </div>
      <div class="table-scroll">
        <table class="finder-table">
          <thead><tr><th>Rank</th><th>Shape &amp; ISA</th><th>Arch / RAM</th><th>Spec</th><th>Region</th><th>Disk</th><th>Est. Rate</th><th>Score/$</th><th>Action</th></tr></thead>
          <tbody>${rows || '<tr><td colspan="9" class="sub">No matching Spot deals for current filters.</td></tr>'}</tbody>
        </table>
      </div>
    </div>
  `;
}

function fmtUsd(val, decimals = 2) {
  const n = Number(val || 0);
  const sign = n < -0.0001 ? '-' : '';
  return `${sign}$${Math.abs(n).toFixed(decimals)}`;
}

function renderBillingEventsHtml(events) {
  if (!Array.isArray(events) || !events.length) return '';
  const badges = events.map((ev) => {
    let cls = 'pill';
    if (ev.type === 'credit_drop' || ev.type === 'rollover_start') cls = 'pill pill-ok';
    else if (ev.type === 'billing_reset') cls = 'pill pill-info';
    else if (ev.type === 'credit_exhausted') cls = 'pill pill-warn';
    else if (ev.type === 'statement_paid') cls = 'pill pill-ok';
    return `<span class="${cls}">${esc(ev.label)}</span>`;
  });
  return `<div class="event-pills">${badges.join('')}</div>`;
}

function renderBillingSpendAndCreditChart(chartDays) {
  if (!Array.isArray(chartDays) || !chartDays.length) {
    return `<div class="chart-card"><div class="chart-hdr"><b>Daily Spend &amp; Credit Drain</b><span class="sub">no data</span></div><div class="sub" style="padding:28px 0;text-align:center;">No billing days in range.</div></div>`;
  }
  const w = 440;
  const h = 112;
  const padL = 6;
  const padR = 6;
  const padT = 8;
  const padB = 8;
  const innerW = w - padL - padR;
  const innerH = h - padT - padB;
  const n = chartDays.length;
  const slotW = innerW / Math.max(1, n);
  const barW = Math.max(3, Math.min(14, slotW * 0.68));
  const maxSpend = Math.max(1, ...chartDays.map((d) => Number(d.gross_usd || 0)));
  const maxCred = Math.max(1, ...chartDays.map((d) => Number(d.credit_remaining_usd || 0)));
  const yMax = Math.max(maxSpend * 1.12, maxCred * 1.05, 5);

  const gridLines = [0, 0.5, 1]
    .map((f) => {
      const y = padT + innerH * (1 - f);
      return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="#243452" stroke-dasharray="2,2" />`;
    })
    .join('');

  const bars = [];
  const credPts = [];
  chartDays.forEach((d, idx) => {
    const cx = padL + (idx + 0.5) * slotW;
    const x = cx - barW / 2;
    const promo = Math.max(0, Number(d.promo_usd || 0));
    const net = Math.max(0, Number(d.net_usd || 0));
    const promoH = (promo / yMax) * innerH;
    const netH = (net / yMax) * innerH;
    const baseY = padT + innerH;
    if (d.is_reset_day) {
      bars.push(`<line x1="${cx.toFixed(1)}" y1="${padT}" x2="${cx.toFixed(1)}" y2="${baseY}" stroke="#38bdf8" stroke-width="1" stroke-dasharray="3,2" opacity="0.65" />`);
    }
    if (promoH > 0.3) {
      bars.push(`<rect x="${x.toFixed(1)}" y="${(baseY - promoH).toFixed(1)}" width="${barW.toFixed(1)}" height="${promoH.toFixed(1)}" fill="#22c55e" opacity="0.85"><title>${esc(d.date)}: Promo ${fmtUsd(promo)} · Net ${fmtUsd(net)} · Credit Left ${fmtUsd(d.credit_remaining_usd)}</title></rect>`);
    }
    if (netH > 0.3) {
      bars.push(`<rect x="${x.toFixed(1)}" y="${(baseY - promoH - netH).toFixed(1)}" width="${barW.toFixed(1)}" height="${netH.toFixed(1)}" fill="#f59e0b" opacity="0.9"><title>${esc(d.date)}: Promo ${fmtUsd(promo)} · Net ${fmtUsd(net)} · Credit Left ${fmtUsd(d.credit_remaining_usd)}</title></rect>`);
    }
    const cy = baseY - (Math.max(0, Number(d.credit_remaining_usd || 0)) / yMax) * innerH;
    credPts.push(`${cx.toFixed(1)},${cy.toFixed(1)}`);
  });

  const credLine = credPts.length > 1
    ? `<polyline fill="none" stroke="#38bdf8" stroke-width="1.8" points="${credPts.join(' ')}" />`
    : '';

  const yLabels = [1, 0.5, 0].map((f) => `<span>$${(yMax * f).toFixed(0)}</span>`).join('');
  const firstLbl = chartDays[0]?.short_date || '';
  const midLbl = chartDays[Math.floor(n / 2)]?.short_date || '';
  const lastLbl = chartDays[n - 1]?.short_date || '';

  return `<div class="chart-card">
    <div class="chart-hdr">
      <b>Daily Spend &amp; Credit Drain</b>
      <div class="chart-legend">
        <span><span style="color:#22c55e">&#9632;</span> Promo/Ultra</span>
        <span><span style="color:#f59e0b">&#9632;</span> Net Billed</span>
        <span><span style="color:#38bdf8">&#9473;</span> Credit Left</span>
      </div>
    </div>
    <div class="chart-body">
      <div class="chart-yaxis">${yLabels}</div>
      <div class="chart-wrap">
        <svg class="chart-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
          ${gridLines}
          ${bars.join('')}
          ${credLine}
        </svg>
      </div>
    </div>
    <div class="chart-xaxis"><span>${esc(firstLbl)}</span><span>${esc(midLbl)}</span><span>${esc(lastLbl)}</span></div>
  </div>`;
}

function renderBillingStatementBalanceChart(chartDays) {
  if (!Array.isArray(chartDays) || !chartDays.length) {
    return `<div class="chart-card"><div class="chart-hdr"><b>Running Statement Balance</b><span class="sub">no data</span></div><div class="sub" style="padding:28px 0;text-align:center;">No billing days in range.</div></div>`;
  }
  const w = 440;
  const h = 112;
  const padL = 6;
  const padR = 6;
  const padT = 8;
  const padB = 8;
  const innerW = w - padL - padR;
  const innerH = h - padT - padB;
  const n = chartDays.length;
  const maxBal = Math.max(5, ...chartDays.map((d) => Number(d.running_statement_balance_usd || 0))) * 1.1;

  const gridLines = [0, 0.5, 1]
    .map((f) => {
      const y = padT + innerH * (1 - f);
      return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="#243452" stroke-dasharray="2,2" />`;
    })
    .join('');

  const pts = [];
  const resetLines = [];
  const circles = [];
  const baseY = padT + innerH;
  chartDays.forEach((d, idx) => {
    const x = padL + (n > 1 ? (idx / (n - 1)) * innerW : innerW / 2);
    const bal = Math.max(0, Number(d.running_statement_balance_usd || 0));
    const y = baseY - (bal / maxBal) * innerH;
    pts.push(`${x.toFixed(1)},${y.toFixed(1)}`);
    if (d.is_reset_day) {
      resetLines.push(`<line x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${baseY}" stroke="#22c55e" stroke-width="1.2" stroke-dasharray="3,2" />`);
      circles.push(`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2.6" fill="#22c55e"><title>${esc(d.date)} · Billing Reset (${fmtUsd(bal)})</title></circle>`);
    } else if (idx === n - 1) {
      circles.push(`<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2.6" fill="#38bdf8"><title>${esc(d.date)} · Running Balance ${fmtUsd(bal)}</title></circle>`);
    }
  });

  const areaPts = pts.length > 1
    ? `${pts[0].split(',')[0]},${baseY} ${pts.join(' ')} ${pts[pts.length - 1].split(',')[0]},${baseY}`
    : '';

  const yLabels = [1, 0.5, 0].map((f) => `<span>$${(maxBal * f).toFixed(0)}</span>`).join('');
  const firstLbl = chartDays[0]?.short_date || '';
  const midLbl = chartDays[Math.floor(n / 2)]?.short_date || '';
  const lastLbl = chartDays[n - 1]?.short_date || '';

  return `<div class="chart-card">
    <div class="chart-hdr">
      <b>Running Statement Balance (Resets on 1st)</b>
      <div class="chart-legend">
        <span><span style="color:#38bdf8">&#9473;</span> Statement Due</span>
        <span><span style="color:#22c55e">&#9478;</span> Billing Reset</span>
      </div>
    </div>
    <div class="chart-body">
      <div class="chart-yaxis">${yLabels}</div>
      <div class="chart-wrap">
        <svg class="chart-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
          ${gridLines}
          ${resetLines.join('')}
          ${areaPts ? `<polygon fill="rgba(56, 189, 248, 0.14)" points="${areaPts}" />` : ''}
          ${pts.length > 1 ? `<polyline fill="none" stroke="#38bdf8" stroke-width="1.8" points="${pts.join(' ')}" />` : ''}
          ${circles.join('')}
        </svg>
      </div>
    </div>
    <div class="chart-xaxis"><span>${esc(firstLbl)}</span><span>${esc(midLbl)}</span><span>${esc(lastLbl)}</span></div>
  </div>`;
}

function renderBillingSettingsPopover(billing) {
  if (!billingShowSettings) return '';
  const st = billing?.settings || {};
  const credits = billing?.credits || {};
  const manualCredits = (credits.grants || []).filter((g) => g.source === 'manual');
  const todayDefault = billing?.today || new Date().toISOString().slice(0, 10);

  const manualListHtml = manualCredits.length
    ? manualCredits
        .map(
          (mc) => `<tr>
            <td><b>${esc(mc.name)}</b><div class="sub">${esc(mc.first_day || '')}${mc.expires_on ? ` → exp ${esc(mc.expires_on)}` : ' · no expiry'}</div></td>
            <td class="num">${fmtUsd(mc.face_value_usd)}</td>
            <td class="num">${fmtUsd(mc.used_total_usd)}</td>
            <td class="num"><b>${fmtUsd(mc.remaining_usd)}</b></td>
            <td><span class="pill ${mc.status === 'active' || mc.status === 'draining' ? 'pill-ok' : mc.status === 'expired' ? 'pill-err' : ''}">${esc(mc.status)}</span></td>
            <td><button class="btn btn-sm btn-danger" data-del-credit="${esc(mc.id)}">Remove</button></td>
          </tr>`
        )
        .join('')
    : '<tr><td colspan="6" class="sub">No manual/extra rollover credits added.</td></tr>';

  return `<div class="popover">
    <div class="sec-hdr">
      <b>Billing &amp; Google AI Ultra Credit Settings</b>
      <button class="btn btn-sm" id="btn-close-billing-settings">Close</button>
    </div>
    <div class="form-grid">
      <label>BigQuery Export Table (blank = auto-discover)
        <input id="bs-table" value="${esc(st.billing_export_table || '')}" placeholder="${esc(billing?.table_fqn || 'project.billing_export.gcp_billing_export_v1_...')}" />
      </label>
      <label>Billing Timezone
        <input id="bs-tz" value="${esc(st.billing_timezone || 'America/Los_Angeles')}" />
      </label>
      <label>Monthly AI Ultra Credit ($)
        <input id="bs-ultra-amt" type="number" min="0" step="1" value="${Number(st.ai_ultra_monthly_usd ?? 100)}" />
      </label>
      <label>Ultra Grant Day (1–28, blank = auto ${credits.inferred_grant_day || 16})
        <input id="bs-grant-day" type="number" min="1" max="28" value="${st.ai_ultra_grant_day != null ? Number(st.ai_ultra_grant_day) : ''}" placeholder="auto (${credits.inferred_grant_day || 16})" />
      </label>
      <label>Auto-Pay Day Next Month (0 = manual only)
        <input id="bs-autopay-day" type="number" min="0" max="28" value="${Number(st.autopay_day ?? 5)}" />
      </label>
    </div>
    <div class="badges">
      <label class="chk"><input type="checkbox" id="bs-ultra-enabled" ${st.ai_ultra_enabled !== false ? 'checked' : ''} /> Enable Monthly AI Ultra Credit Tracking</label>
      <label class="chk"><input type="checkbox" id="bs-rollover-enabled" ${st.ai_ultra_rollover_enabled !== false ? 'checked' : ''} /> Allow Unspent Rollover Carry</label>
      <button class="btn btn-sm btn-primary" id="btn-save-billing-settings">Save Billing Settings</button>
    </div>
    <hr style="border:0;border-top:1px solid var(--bd);width:100%;" />
    <div><b>Extra &amp; Rollover Credit Entries</b> <span class="sub">(manually add leftover GCP promotional/rollover credits; decremented automatically as BQ applies promo credits)</span></div>
    <div class="table-scroll">
      <table>
        <thead><tr><th>Credit</th><th class="num">Initial</th><th class="num">Used</th><th class="num">Remaining</th><th>Status</th><th>Action</th></tr></thead>
        <tbody>${manualListHtml}</tbody>
      </table>
    </div>
    <div class="form-grid">
      <label>Credit Label<input id="bc-name" value="${esc(billingCreditDraft.name)}" placeholder="Rollover / Promo Credit" /></label>
      <label>Amount ($)<input id="bc-amt" type="number" min="0" step="0.01" value="${esc(billingCreditDraft.initial_usd)}" placeholder="50.00" /></label>
      <label>Start Date<input id="bc-start" type="date" value="${esc(billingCreditDraft.start_date || todayDefault)}" /></label>
      <label>Expires On (optional)<input id="bc-exp" type="date" value="${esc(billingCreditDraft.expires_on)}" /></label>
    </div>
    <div class="badges">
      <button class="btn btn-sm btn-primary" id="btn-add-manual-credit">+ Add Rollover Credit</button>
    </div>
  </div>`;
}

function renderBillingTab() {
  const billing = state?.billing || null;
  if (!billing) {
    return `<div class="sec">
      <div class="banner">
        <div class="sec-hdr">
          <span>${billingLoading ? 'Querying BigQuery billing export...' : 'BigQuery billing data not loaded yet.'}</span>
          <button class="btn btn-sm btn-primary" id="btn-refresh-billing">Load Billing Data</button>
        </div>
      </div>
    </div>`;
  }

  const cur = billing.current_statement;
  const last = billing.last_statement;
  const credits = billing.credits || {};
  const statements = billing.statements || [];
  const weeks = billing.weeks || [];
  const days = billing.days || [];
  const chartDays = billing.chart_days || [];

  const curProjBadge = billing.project ? ` (${billing.project})` : '';
  const sourceLabel = billing.source === 'demo'
    ? 'Demo Billing Export'
    : billing.table_fqn
      ? `BQ: ${billing.table_fqn}`
      : 'BigQuery Export';

  let statusBanner = '';
  if (billing.source === 'unconfigured') {
    statusBanner = `<div class="banner banner-warn">
      <div class="sec-hdr">
        <span><b>No BigQuery Billing Export Table Found:</b> Auto-discovery checked datasets in <code>${esc(billing.project || 'active project')}</code>. Enable BigQuery Standard Usage Billing Export in GCP Console or set the table FQN in Billing Settings.</span>
        <button class="btn btn-sm" id="btn-open-bq-settings-inline">Configure Table</button>
      </div>
    </div>`;
  } else if (billing.source === 'error') {
    statusBanner = `<div class="banner banner-err"><b>BigQuery Billing Error:</b> ${esc(billing.error || 'Unknown error')}</div>`;
  } else if (billingScope !== 'all') {
    statusBanner = `<div class="banner"><span class="sub">Showing filtered spend for <b>${esc(billingScope === 'project' ? `Project: ${billing.project || 'active'}` : 'Compute Engine & Spot')}</b>. Available AI Ultra &amp; Rollover credits reflect whole billing account totals.</span></div>`;
  }

  // Last statement payment summary & toggle button
  let lastStatusPill = '';
  let lastSub = 'No prior closed statement yet';
  let lastActionBtn = '';
  if (last) {
    const p = last.payment || {};
    if (last.status === 'paid') {
      lastStatusPill = '<span class="pill pill-ok">Paid</span>';
      lastSub = `${p.paid_date ? `Paid ${p.paid_date}` : 'Settled'}${p.manual ? ' (manual)' : ' (auto)'} · Gross ${fmtUsd(last.gross_usd)}`;
      lastActionBtn = `<button class="btn btn-sm" data-toggle-paid="${esc(last.invoice_month)}" data-next-paid="0">Mark Unpaid</button>`;
    } else if (last.status === 'zero_due') {
      lastStatusPill = '<span class="pill pill-ok">$0 Due</span>';
      lastSub = `Covered by ${fmtUsd(last.promo_usd)} credits · Gross ${fmtUsd(last.gross_usd)}`;
    } else {
      lastStatusPill = '<span class="pill pill-warn">Pending Payment</span>';
      lastSub = `${p.expected_pay_date ? `Auto-pay est. ${p.expected_pay_date}` : 'Manual settlement'} · Gross ${fmtUsd(last.gross_usd)}`;
      lastActionBtn = `<button class="btn btn-sm btn-primary" data-toggle-paid="${esc(last.invoice_month)}" data-next-paid="1">Mark Paid</button>`;
    }
  }

  const totalRem = Number(credits.total_remaining_usd || 0);
  const monthlyAmt = Math.max(1, Number(credits.ai_ultra_monthly_usd || 100));
  const poolDenom = Math.max(monthlyAmt, totalRem);
  const poolPct = Math.max(0, Math.min(100, (totalRem / poolDenom) * 100));

  const nextDropText = !credits.ai_ultra_enabled
    ? 'Disabled'
    : credits.dropped_this_month
      ? `+$${Number(credits.ai_ultra_monthly_usd || 100).toFixed(0)} active · Next ${credits.next_drop_date ? formatShortDate(credits.next_drop_date) : 'next mo'}`
      : credits.next_drop_date
        ? `+$${Number(credits.ai_ultra_monthly_usd || 100).toFixed(0)} on ${formatShortDate(credits.next_drop_date)}`
        : '—';
  const nextDropSub = !credits.ai_ultra_enabled
    ? 'Enable in Billing Settings'
    : `in ${credits.days_until_next_drop ?? '?'}d (day ${credits.effective_grant_day} · ${credits.grant_day_source === 'configured' ? 'configured' : credits.grant_day_source === 'auto_bq' ? 'auto-detected' : 'default'})`;

  // Filter days by month selector
  const monthOptions = statements.map((s) => `<option value="${esc(s.invoice_month)}" ${billingMonthFilter === s.invoice_month ? 'selected' : ''}>${esc(s.label)} (${fmtUsd(s.net_due_usd)})</option>`).join('');
  let visibleDays = days;
  if (billingMonthFilter === 'recent45') visibleDays = days.slice(0, 45);
  else if (billingMonthFilter !== 'all') visibleDays = days.filter((d) => d.invoice_month === billingMonthFilter);

  // Build breakdown table based on selected view
  let tableHtml = '';
  if (billingView === 'daily') {
    const dayRowsHtml = visibleDays
      .map((d) => {
        const key = `day:${d.invoice_month}:${d.date}`;
        const expanded = expandedBillingKeys.has(key);
        const hasSvcs = Array.isArray(d.services) && d.services.length > 0;
        const pctLeft = Math.max(0, Math.min(100, (Number(d.credit_remaining_usd || 0) / poolDenom) * 100));
        const detailHtml = expanded && hasSvcs
          ? `<tr class="billing-detail-row"><td colspan="8">
              <div class="sub" style="margin-bottom:4px;"><b>${esc(d.date)}</b> (${esc(d.statement_label)} statement) service breakdown${d.spot_gross_usd > 0 ? ` · Spot Compute gross ${fmtUsd(d.spot_gross_usd)}` : ''}:</div>
              <div class="stat-strip">${d.services.map((s) => `<span><b>${esc(s.service)}</b>: gross ${fmtUsd(s.gross_usd)}${s.promo_usd > 0 ? `, promo -${fmtUsd(s.promo_usd)}` : ''}${s.discount_usd > 0 ? `, disc -${fmtUsd(s.discount_usd)}` : ''} &rarr; <b>${fmtUsd(s.net_usd)}</b></span>`).join('')}</div>
            </td></tr>`
          : '';
        return `<tr class="${hasSvcs ? 'row-expandable' : ''} ${d.is_reset_day ? 'row-reset' : ''}" ${hasSvcs ? `data-expand-billing="${esc(key)}"` : ''}>
          <td>
            <div><b>${esc(d.date)}</b> ${d.date === billing.today ? '<span class="pill pill-info">Today</span>' : ''} ${hasSvcs ? `<span class="sub">${expanded ? '▾' : '▸'}</span>` : ''}</div>
            ${renderBillingEventsHtml(d.events)}
          </td>
          <td><span class="pill ${d.is_current_statement ? 'pill-info' : ''}">${esc(d.statement_label)}</span></td>
          <td class="num">${fmtUsd(d.gross_usd)}</td>
          <td class="num">${d.discount_usd > 0.0001 ? `-${fmtUsd(d.discount_usd)}` : '—'}</td>
          <td class="num" style="color:${d.promo_usd > 0.0001 ? 'var(--ok)' : 'var(--fg2)'};">${d.promo_usd > 0.0001 ? `-${fmtUsd(d.promo_usd)}` : '—'}</td>
          <td class="num"><b>${fmtUsd(d.net_usd)}</b></td>
          <td class="num" style="min-width:92px;">
            <div>${fmtUsd(d.credit_remaining_usd)}</div>
            ${d.credit_remaining_usd > 0.005 ? `<div class="credit-bar-track"><div class="credit-bar-fill" style="width:${pctLeft.toFixed(1)}%"></div></div>` : ''}
          </td>
          <td class="num"><b>${fmtUsd(d.running_statement_balance_usd)}</b></td>
        </tr>${detailHtml}`;
      })
      .join('');

    tableHtml = `<div class="sec-hdr">
        <b>Day-by-Day Spend, Credit Drain &amp; Running Statement Balance</b>
        <div class="badges">
          <select id="billing-month-filter">
            <option value="recent45" ${billingMonthFilter === 'recent45' ? 'selected' : ''}>Last 45 Days</option>
            <option value="all" ${billingMonthFilter === 'all' ? 'selected' : ''}>All Loaded Days (${days.length})</option>
            ${monthOptions}
          </select>
        </div>
      </div>
      <div class="table-scroll">
        <table>
          <thead><tr><th>Date &amp; Milestones</th><th>Statement</th><th class="num">Gross</th><th class="num">Discounts</th><th class="num">Promo / Ultra</th><th class="num">Net Added</th><th class="num">Credit Left</th><th class="num">Statement Bal</th></tr></thead>
          <tbody>${dayRowsHtml || '<tr><td colspan="8" class="sub">No daily billing rows available.</td></tr>'}</tbody>
        </table>
      </div>`;
  } else if (billingView === 'weekly') {
    const weekRowsHtml = weeks
      .map(
        (w) => `<tr>
          <td><b>${esc(w.label)}</b><div class="sub">${esc(w.week_key)} · ${w.days_count}d</div></td>
          <td class="num">${fmtUsd(w.gross_usd)}</td>
          <td class="num">${w.discount_usd > 0.0001 ? `-${fmtUsd(w.discount_usd)}` : '—'}</td>
          <td class="num" style="color:${w.promo_usd > 0.0001 ? 'var(--ok)' : 'var(--fg2)'};">${w.promo_usd > 0.0001 ? `-${fmtUsd(w.promo_usd)}` : '—'}</td>
          <td class="num"><b>${fmtUsd(w.net_usd)}</b></td>
          <td class="num">${fmtUsd(w.spot_gross_usd)}</td>
          <td class="num">${fmtUsd(w.daily_avg_net_usd)}/d</td>
          <td>${(w.top_services || []).map((s) => `<span class="pill">${esc(s.service)} $${Number(s.gross_usd).toFixed(2)}</span>`).join(' ') || '—'}</td>
        </tr>`
      )
      .join('');
    tableHtml = `<div class="sec-hdr"><b>Weekly Spend Rollup (Mon–Sun)</b><span class="sub">${weeks.length} week(s)</span></div>
      <div class="table-scroll">
        <table>
          <thead><tr><th>Week</th><th class="num">Gross</th><th class="num">Discounts</th><th class="num">Promo / Ultra</th><th class="num">Net Total</th><th class="num">Spot Gross</th><th class="num">Daily Avg</th><th>Top Services</th></tr></thead>
          <tbody>${weekRowsHtml || '<tr><td colspan="8" class="sub">No weekly billing rows available.</td></tr>'}</tbody>
        </table>
      </div>`;
  } else {
    const monthRowsHtml = statements
      .map((s) => {
        const key = `mon:${s.invoice_month}`;
        const expanded = expandedBillingKeys.has(key);
        const p = s.payment || {};
        const statusPill = s.is_current
          ? '<span class="pill pill-info">Open</span>'
          : s.status === 'paid'
            ? '<span class="pill pill-ok">Paid</span>'
            : s.status === 'zero_due'
              ? '<span class="pill pill-ok">$0 Due</span>'
              : '<span class="pill pill-warn">Pending Payment</span>';
        const settleCell = s.is_current
          ? `<span class="sub">Resets 1st · Day ${s.days_elapsed || 1}/${s.days_in_month || 30}</span>`
          : s.status === 'zero_due'
            ? '<span class="sub">$0.00 balance</span>'
            : `<div class="badges">${p.paid ? `<span class="sub">${esc(p.paid_date || 'Paid')}</span> <button class="btn btn-sm" data-toggle-paid="${esc(s.invoice_month)}" data-next-paid="0">Mark Unpaid</button>` : `<span class="sub">${p.expected_pay_date ? `Est. ${esc(p.expected_pay_date)}` : 'Unpaid'}</span> <button class="btn btn-sm btn-primary" data-toggle-paid="${esc(s.invoice_month)}" data-next-paid="1">Mark Paid</button>`}</div>`;
        const detailHtml = expanded && s.services?.length
          ? `<tr class="billing-detail-row"><td colspan="7">
              <div class="table-scroll"><table><thead><tr><th>Service</th><th class="num">Share</th><th class="num">Gross</th><th class="num">Credits / Disc</th><th class="num">Net Due</th></tr></thead>
              <tbody>${s.services.map((sv) => `<tr><td>${esc(sv.service)}</td><td class="num">${sv.pct_of_gross}%</td><td class="num">${fmtUsd(sv.gross_usd)}</td><td class="num">-${fmtUsd(sv.promo_usd + sv.discount_usd)}</td><td class="num"><b>${fmtUsd(sv.net_usd)}</b></td></tr>`).join('')}</tbody></table></div>
            </td></tr>`
          : '';
        return `<tr class="row-expandable" data-expand-billing="${esc(key)}">
          <td><b>${esc(s.label)}</b> <span class="sub">${expanded ? '▾' : '▸'}</span></td>
          <td>${statusPill}</td>
          <td class="num">${fmtUsd(s.gross_usd)}</td>
          <td class="num">${s.discount_usd > 0.0001 ? `-${fmtUsd(s.discount_usd)}` : '—'}</td>
          <td class="num" style="color:${s.promo_usd > 0.0001 ? 'var(--ok)' : 'var(--fg2)'};">${s.promo_usd > 0.0001 ? `-${fmtUsd(s.promo_usd)}` : '—'}</td>
          <td class="num"><b>${fmtUsd(s.net_due_usd)}</b></td>
          <td>${settleCell}</td>
        </tr>${detailHtml}`;
      })
      .join('');
    tableHtml = `<div class="sec-hdr"><b>Monthly Billing Statements</b><span class="sub">Click any month row for service breakdown</span></div>
      <div class="table-scroll">
        <table>
          <thead><tr><th>Statement</th><th>Status</th><th class="num">Gross</th><th class="num">Discounts</th><th class="num">Promo / Ultra</th><th class="num">Statement Balance</th><th>Settlement</th></tr></thead>
          <tbody>${monthRowsHtml || '<tr><td colspan="7" class="sub">No statements available.</td></tr>'}</tbody>
        </table>
      </div>`;
  }

  // Bottom 2-col: Credit Grants Ledger + Current Statement Services
  const grantRows = (credits.grants || [])
    .slice(0, 10)
    .map((g) => {
      const stPill = g.status === 'active' || g.status === 'draining'
        ? 'pill-ok'
        : g.status === 'expired'
          ? 'pill-err'
          : '';
      return `<tr>
        <td><b>${esc(g.name)}</b><div class="sub">${esc(g.source === 'manual' ? 'Manual Rollover' : 'BQ Observed')} · ${esc(g.first_day || '')}${g.last_day && g.last_day !== g.first_day ? ` → ${esc(g.last_day)}` : ''}</div></td>
        <td class="num">${fmtUsd(g.face_value_usd)}</td>
        <td class="num">${fmtUsd(g.used_total_usd)}</td>
        <td class="num"><b>${fmtUsd(g.remaining_usd)}</b></td>
        <td><span class="pill ${stPill}">${esc(g.status)}</span></td>
      </tr>`;
    })
    .join('');

  const curSvcs = (cur?.services || []).slice(0, 10)
    .map(
      (sv) => `<tr>
        <td><b>${esc(sv.service)}</b><div class="credit-bar-track"><div class="credit-bar-fill" style="width:${Math.min(100, Number(sv.pct_of_gross || 0)).toFixed(1)}%"></div></div></td>
        <td class="num">${fmtUsd(sv.gross_usd)}</td>
        <td class="num">-${fmtUsd(sv.promo_usd + sv.discount_usd)}</td>
        <td class="num"><b>${fmtUsd(sv.net_usd)}</b></td>
      </tr>`
    )
    .join('');

  return `
    <div class="sec">
      <div class="sec-hdr">
        <div class="badges">
          <div class="seg" role="group" aria-label="Billing Scope">
            <button class="seg-btn ${billingScope === 'all' ? 'seg-active' : ''}" data-billing-scope="all">All Account</button>
            <button class="seg-btn ${billingScope === 'project' ? 'seg-active' : ''}" data-billing-scope="project">Active Project${esc(curProjBadge)}</button>
            <button class="seg-btn ${billingScope === 'compute' ? 'seg-active' : ''}" data-billing-scope="compute">Compute &amp; Spot</button>
          </div>
          <div class="seg" role="group" aria-label="Billing Breakdown View">
            <button class="seg-btn ${billingView === 'daily' ? 'seg-active' : ''}" data-billing-view="daily">Daily</button>
            <button class="seg-btn ${billingView === 'weekly' ? 'seg-active' : ''}" data-billing-view="weekly">Weekly</button>
            <button class="seg-btn ${billingView === 'monthly' ? 'seg-active' : ''}" data-billing-view="monthly">Monthly</button>
          </div>
        </div>
        <div class="badges">
          <span class="sub">${esc(sourceLabel)}</span>
          <button class="btn btn-sm" id="btn-toggle-billing-settings">Billing Settings</button>
          <button class="btn btn-sm" id="btn-refresh-billing" ${busy ? 'disabled' : ''}>${billingLoading ? 'Refreshing...' : 'Refresh Billing'}</button>
        </div>
      </div>
      ${statusBanner}
      ${renderBillingSettingsPopover(billing)}
      <div class="kpi-grid">
        <div class="kpi">
          <div class="kpi-label">Current Period (${esc(cur?.label || 'Open')})</div>
          <div class="kpi-val">${fmtUsd(cur?.net_due_usd)} <span class="pill pill-info">Open</span></div>
          <div class="kpi-sub">Reset $0.00 on 1st · Day ${cur?.days_elapsed || 1}/${cur?.days_in_month || 30} · Avg ${fmtUsd(cur?.daily_avg_net_usd)}/d</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Last Statement (${esc(last?.label || 'None')})</div>
          <div class="kpi-val">${last ? fmtUsd(last.net_due_usd) : '—'} ${lastStatusPill} ${lastActionBtn}</div>
          <div class="kpi-sub">${esc(lastSub)}</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Available Credit Pool</div>
          <div class="kpi-val">${fmtUsd(totalRem)}</div>
          <div class="kpi-sub">AI Ultra ${fmtUsd(credits.ultra_remaining_usd)} · Rollover ${fmtUsd(credits.rollover_remaining_usd)}</div>
          <div class="credit-bar-track"><div class="credit-bar-fill" style="width:${poolPct.toFixed(1)}%"></div></div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Next Google AI Ultra Credit</div>
          <div class="kpi-val">${esc(nextDropText)}</div>
          <div class="kpi-sub">${esc(nextDropSub)}</div>
        </div>
      </div>
      <div class="chart-grid">
        ${renderBillingSpendAndCreditChart(chartDays)}
        ${renderBillingStatementBalanceChart(chartDays)}
      </div>
      ${tableHtml}
      <div class="billing-two-col">
        <div class="sec">
          <b>Credit Grants &amp; Rollover Ledger</b>
          <div class="table-scroll">
            <table>
              <thead><tr><th>Grant</th><th class="num">Total</th><th class="num">Used</th><th class="num">Left</th><th>Status</th></tr></thead>
              <tbody>${grantRows || '<tr><td colspan="5" class="sub">No promotion/rollover credits recorded yet.</td></tr>'}</tbody>
            </table>
          </div>
        </div>
        <div class="sec">
          <b>${esc(cur?.label || 'Current')} Services Breakdown</b>
          <div class="table-scroll">
            <table>
              <thead><tr><th>Service</th><th class="num">Gross</th><th class="num">Credits</th><th class="num">Net</th></tr></thead>
              <tbody>${curSvcs || '<tr><td colspan="4" class="sub">No service spend yet in current period.</td></tr>'}</tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  `;
}

function bindChartHoverEvents() {
  document.querySelectorAll('.chart-svg[data-chart-id]').forEach((svg) => {
    const chartId = svg.getAttribute('data-chart-id');
    const info = chartDataRegistry[chartId];
    if (!info || !info.seriesData.length) return;
    const tip = document.getElementById(`tip-${chartId}`);
    const xline = svg.querySelector('.chart-xline');

    svg.addEventListener('mouseenter', () => {
      hoveredChartId = chartId;
    });
    svg.addEventListener('mousemove', (e) => {
      hoveredChartId = chartId;
      const rect = svg.getBoundingClientRect();
      if (!rect.width) return;
      const svgX = ((e.clientX - rect.left) / rect.width) * info.w;
      const clampedX = Math.max(info.padL, Math.min(info.padL + info.innerW, svgX));
      const frac = info.innerW > 0 ? (clampedX - info.padL) / info.innerW : 0;
      if (xline) {
        xline.setAttribute('x1', clampedX.toFixed(1));
        xline.setAttribute('x2', clampedX.toFixed(1));
      }
      if (tip) {
        const span = info.maxTs - info.minTs;
        const hoverTs = span > 0 ? info.minTs + frac * span : info.minTs;
        let bestTimeStr = '';
        let bestDist = Infinity;
        const rows = info.seriesData
          .map((s) => {
            if (!s.points.length) return '';
            let nearest = s.points[0];
            let minD = Math.abs(nearest.ts - hoverTs);
            for (let i = 1; i < s.points.length; i += 1) {
              const d = Math.abs(s.points[i].ts - hoverTs);
              if (d < minD) {
                minD = d;
                nearest = s.points[i];
              }
            }
            if (minD < bestDist) {
              bestDist = minD;
              bestTimeStr = nearest.t || '';
            }
            const extraStr = nearest.extra ? ` <span class="sub">(${esc(nearest.extra)})</span>` : '';
            return `<div><span style="color:${s.color}">&#9632;</span> ${esc(s.name)}: <b>${nearest.v.toFixed(info.fmtDecimals)}${esc(info.unit)}</b>${extraStr}</div>`;
          })
          .filter(Boolean)
          .join('');
        tip.innerHTML = `<div class="sub" style="margin-bottom:2px;">${esc(bestTimeStr)}</div>${rows}`;
        tip.classList.toggle('tip-left', frac > 0.55);
        tip.style.display = 'block';
      }
    });
    svg.addEventListener('mouseleave', () => {
      if (hoveredChartId === chartId) hoveredChartId = '';
      if (xline) {
        xline.setAttribute('x1', '-10');
        xline.setAttribute('x2', '-10');
      }
      if (tip) tip.style.display = 'none';
    });
  });
}

function readSshdDraftFromDom() {
  sshdDraft.pubkey_auth = Boolean(document.getElementById('sd-pubkey')?.checked);
  sshdDraft.allow_tcp_forwarding = Boolean(document.getElementById('sd-tcp')?.checked);
  sshdDraft.allow_agent_forwarding = Boolean(document.getElementById('sd-agent')?.checked);
  sshdDraft.include_local_keys = Boolean(document.getElementById('sd-local-keys')?.checked);
  sshdDraft.sync_local_ssh_config = Boolean(document.getElementById('sd-sync-local')?.checked);
  sshdDraft.disable_oslogin = Boolean(document.getElementById('sd-oslogin')?.checked);
  sshdDraft.gateway_ports = document.getElementById('sd-gw')?.value || 'no';
  sshdDraft.client_alive_interval = Number(document.getElementById('sd-alive')?.value || 30);
  sshdDraft.max_sessions = Number(document.getElementById('sd-sessions')?.value || 200);
  sshdDraft.port = Number(document.getElementById('sd-port')?.value || 22);
  sshdDraft.extra_public_keys = document.getElementById('sd-extra-keys')?.value || '';
  sshdDraft.custom_lines = document.getElementById('sd-custom-lines')?.value || '';
}

function buildSshdToolArgs(confirmFlag) {
  readSshdDraftFromDom();
  const extraKeys = sshdDraft.extra_public_keys.split('\n').map((s) => s.trim()).filter(Boolean);
  return {
    targets: sshModal.target === 'all' ? 'all' : [sshModal.target],
    zone: sshModal.zone || undefined,
    sshd_config: {
      use_defaults: true,
      pubkey_auth: sshdDraft.pubkey_auth,
      allow_tcp_forwarding: sshdDraft.allow_tcp_forwarding,
      allow_agent_forwarding: sshdDraft.allow_agent_forwarding,
      gateway_ports: sshdDraft.gateway_ports,
      client_alive_interval: sshdDraft.client_alive_interval,
      max_sessions: sshdDraft.max_sessions,
      port: sshdDraft.port,
      custom_lines: sshdDraft.custom_lines,
    },
    extra_public_keys: extraKeys.length ? extraKeys : undefined,
    include_local_keys: sshdDraft.include_local_keys,
    disable_oslogin: sshdDraft.disable_oslogin,
    sync_local_ssh_config: sshdDraft.sync_local_ssh_config,
    confirm: confirmFlag,
  };
}

function readLaunchDraftFromDom() {
  launchDraft.name = document.getElementById('ql-name')?.value || launchDraft.name;
  launchDraft.machine_type = document.getElementById('ql-machine')?.value || launchDraft.machine_type;
  launchDraft.region = document.getElementById('ql-region')?.value || launchDraft.region;
  launchDraft.os_preset = document.getElementById('ql-os')?.value || launchDraft.os_preset;
  launchDraft.disk_gb = Number(document.getElementById('ql-disk')?.value || 20);
  launchDraft.disk_type = document.getElementById('ql-disk-type')?.value || launchDraft.disk_type;
  const idleVal = document.getElementById('ql-idle')?.value;
  launchDraft.idle_shutdown_minutes = idleVal !== undefined && idleVal !== '' ? Number(idleVal) : null;
  launchDraft.max_runtime_minutes = Number(document.getElementById('ql-ttl')?.value || 0);
  launchDraft.floor = Boolean(document.getElementById('ql-floor')?.checked);
  launchDraft.install_ops_agent = Boolean(document.getElementById('ql-ops')?.checked);
  launchDraft.configure_native_sshd = Boolean(document.getElementById('ql-sshd')?.checked);
  launchDraft.sccache_nvme = Boolean(document.getElementById('ql-sccache-nvme')?.checked);
  if (document.getElementById('ql-sccache-dir')) launchDraft.sccache_dir = document.getElementById('ql-sccache-dir').value || '/mnt/sccache';
  if (document.getElementById('ql-sccache-gcs')) launchDraft.sccache_gcs_bucket = document.getElementById('ql-sccache-gcs').value;

  if (document.getElementById('ql-pkgs')) launchDraft.packages = document.getElementById('ql-pkgs').value;
  if (document.getElementById('ql-sa')) launchDraft.service_account = document.getElementById('ql-sa').value;
  if (document.getElementById('ql-net')) launchDraft.network_tier = document.getElementById('ql-net').value;
  if (document.getElementById('ql-access')) launchDraft.access_mode = document.getElementById('ql-access').value;
  if (document.getElementById('ql-prefix')) launchDraft.ssh_alias_prefix = document.getElementById('ql-prefix').value;
  if (document.getElementById('ql-sshd-lines')) launchDraft.custom_sshd_lines = document.getElementById('ql-sshd-lines').value;
  if (document.getElementById('ql-extra-keys')) launchDraft.extra_ssh_keys = document.getElementById('ql-extra-keys').value;
  if (document.getElementById('ql-use-req')) launchDraft.use_requirements = Boolean(document.getElementById('ql-use-req').checked);
  if (document.getElementById('ql-gh-en')) launchDraft.gh_enabled = Boolean(document.getElementById('ql-gh-en').checked);
  if (document.getElementById('ql-req-arch')) launchDraft.req_arch = document.getElementById('ql-req-arch').value;
  if (document.getElementById('ql-req-isa')) launchDraft.req_isa = document.getElementById('ql-req-isa').value;
  if (document.getElementById('ql-req-vcpu')) launchDraft.req_min_vcpu = Number(document.getElementById('ql-req-vcpu').value || 1);
  if (document.getElementById('ql-req-ram')) launchDraft.req_min_ram_gb = Number(document.getElementById('ql-req-ram').value || 1);
  if (document.getElementById('ql-req-rvcpu')) launchDraft.req_runner_vcpu = Number(document.getElementById('ql-req-rvcpu').value || 1);
  if (document.getElementById('ql-req-rram')) launchDraft.req_runner_ram_gb = Number(document.getElementById('ql-req-rram').value || 1);
  if (document.getElementById('ql-req-auto')) launchDraft.req_auto_shape = Boolean(document.getElementById('ql-req-auto').checked);
  if (document.getElementById('ql-gh-target')) launchDraft.gh_target = document.getElementById('ql-gh-target').value;
  if (document.getElementById('ql-gh-count')) launchDraft.gh_runner_count = document.getElementById('ql-gh-count').value || 'auto';
  if (document.getElementById('ql-gh-labels')) launchDraft.gh_labels = document.getElementById('ql-gh-labels').value;
  if (document.getElementById('ql-gh-secret')) launchDraft.gh_secret = document.getElementById('ql-gh-secret').value;
  if (document.getElementById('ql-gh-eph')) launchDraft.gh_ephemeral = Boolean(document.getElementById('ql-gh-eph').checked);

  const bundleNodes = document.querySelectorAll('[data-ql-bundle]');
  if (bundleNodes.length) {
    const bundles = [];
    bundleNodes.forEach((chk) => {
      if (chk.checked) bundles.push(chk.getAttribute('data-ql-bundle'));
    });
    launchDraft.package_bundles = bundles;
  }
}

function buildLaunchToolArgs(confirmFlag) {
  readLaunchDraftFromDom();
  const extraPkgs = launchDraft.packages.split(',').map((s) => s.trim()).filter(Boolean);
  const extraKeys = launchDraft.extra_ssh_keys.split('\n').map((s) => s.trim()).filter(Boolean);
  const args = {
    name: launchDraft.name,
    machine_type: launchDraft.use_requirements && launchDraft.req_auto_shape ? undefined : launchDraft.machine_type,
    region: launchDraft.region,
    os_preset: launchDraft.os_preset,
    disk_gb: launchDraft.disk_gb,
    disk_type: launchDraft.disk_type,
    package_bundles: launchDraft.package_bundles,
    packages: extraPkgs.length ? extraPkgs : undefined,
    network_tier: launchDraft.network_tier,
    access_mode: launchDraft.access_mode,
    max_runtime_minutes: launchDraft.max_runtime_minutes,
    idle_shutdown_minutes: launchDraft.floor ? 0 : (launchDraft.idle_shutdown_minutes ?? 30),
    floor: launchDraft.floor || undefined,
    service_account: launchDraft.service_account || undefined,
    extra_ssh_keys: extraKeys.length ? extraKeys : undefined,
    ssh_alias_prefix: launchDraft.ssh_alias_prefix,
    install_ops_agent: launchDraft.install_ops_agent,
    configure_native_sshd: launchDraft.configure_native_sshd,
    sccache_nvme: launchDraft.sccache_nvme,
    sccache_dir: launchDraft.sccache_nvme ? launchDraft.sccache_dir.trim() || '/mnt/sccache' : undefined,
    build_farm_config: launchDraft.sccache_nvme
      ? {
          sccache_nvme: true,
          sccache_dir: launchDraft.sccache_dir.trim() || '/mnt/sccache',
          sccache_gcs_bucket: launchDraft.sccache_gcs_bucket.trim() || undefined,
        }
      : undefined,
    sshd_config: launchDraft.custom_sshd_lines.trim() ? { use_defaults: true, custom_lines: launchDraft.custom_sshd_lines } : undefined,
    confirm: confirmFlag,
  };
  if (launchDraft.use_requirements) {
    args.instance_requirements = {
      arch: launchDraft.req_arch,
      required_isa: launchDraft.req_isa.split(',').map((s) => s.trim()).filter(Boolean),
      min_vcpu: launchDraft.req_min_vcpu,
      min_ram_gb: launchDraft.req_min_ram_gb,
      min_vcpu_per_runner: launchDraft.req_runner_vcpu,
      min_ram_gb_per_runner: launchDraft.req_runner_ram_gb,
    };
  }
  if (launchDraft.gh_enabled && launchDraft.gh_target.trim()) {
    const rc = launchDraft.gh_runner_count.trim();
    args.github_runner = {
      target: launchDraft.gh_target.trim(),
      runner_count: rc && rc !== 'auto' ? Number(rc) : 'auto',
      labels: launchDraft.gh_labels.split(',').map((s) => s.trim()).filter(Boolean),
      ephemeral: launchDraft.gh_ephemeral,
      token_secret_name: launchDraft.gh_secret.trim() || undefined,
    };
  }
  return args;
}

function bindEvents() {
  document.querySelectorAll('[data-tab]').forEach((el) => {
    el.addEventListener('click', async () => {
      activeTab = el.getAttribute('data-tab') || 'fleet';
      render();
      syncOpsAutoRefresh();
      if (activeTab === 'ops' && state?.instances?.length) {
        opsAutoLoaded = true;
        await pollObservabilityTick();
      } else if (activeTab === 'billing' && !state?.billing) {
        await refreshBillingReport(false, true);
      }
    });
  });

  document.getElementById('kpi-billing-jump')?.addEventListener('click', async () => {
    activeTab = 'billing';
    render();
    syncOpsAutoRefresh();
    if (!state?.billing) {
      await refreshBillingReport(false, true);
    }
  });

  document.querySelectorAll('[data-copy]').forEach((btn) => {
    btn.addEventListener('click', () => {
      copyText(btn.getAttribute('data-copy') || '', btn.getAttribute('data-copy-id') || 'copy');
    });
  });

  // Header & Settings
  document.getElementById('btn-refresh')?.addEventListener('click', async () => {
    await callTool('spot_dashboard', {}, 'Refreshing dashboard');
    if (activeTab === 'ops' || state?.fleet_telemetry?.instances_metrics?.length) {
      await pollObservabilityTick();
    }
    if (activeTab === 'finder') {
      await refreshSpotDeals();
    }
    if (activeTab === 'billing' || state?.billing) {
      await refreshBillingReport(activeTab === 'billing', activeTab === 'billing');
    }
  });
  document.getElementById('btn-toggle-settings')?.addEventListener('click', () => {
    showSettings = !showSettings;
    render();
  });
  document.getElementById('btn-close-settings')?.addEventListener('click', () => {
    showSettings = false;
    render();
  });
  document.getElementById('btn-toggle-mode')?.addEventListener('click', async () => {
    const nextDemo = state?.connection_mode !== 'demo';
    await callTool('spot_configure', { demo_mode: nextDemo }, nextDemo ? 'Switching to Demo Mode' : 'Switching to Live GCP');
    await callTool('spot_dashboard', {}, 'Refreshing');
  });
  document.getElementById('btn-save-settings')?.addEventListener('click', async () => {
    const gcp_project = document.getElementById('cfg-project')?.value.trim() || '';
    const default_geo_area = document.getElementById('cfg-geo-area')?.value || 'north_america';
    const default_region = document.getElementById('cfg-region')?.value || 'us-central1';
    const hook_mode = document.getElementById('cfg-hook-mode')?.value || 'enforce';
    const raw = document.getElementById('cfg-prefixes')?.value || 'spot-';
    const allowed_name_prefixes = raw.split(',').map((s) => s.trim()).filter(Boolean);
    await callTool('spot_configure', { gcp_project, default_geo_area, default_region, hook_mode, allowed_name_prefixes }, 'Saving settings');
    showSettings = false;
    await callTool('spot_dashboard', {}, 'Refreshing');
  });

  // Quick Launch Modal triggers & live draft sync
  const openLaunchModal = (preset = {}) => {
    launchDraft.machine_type = preset.machine_type || launchDraft.machine_type;
    launchDraft.region = preset.region || state?.config?.default_region || launchDraft.region;
    launchDraft.disk_type = preset.disk_type || launchDraft.disk_type;
    launchDraft.name = suggestVmName(preset.arch || 'spot', launchDraft.machine_type);
    launchPreview = null;
    launchModalOpen = true;
    render();
  };
  document.getElementById('btn-open-new-vm')?.addEventListener('click', () => openLaunchModal());
  document.getElementById('btn-fleet-new-vm')?.addEventListener('click', () => openLaunchModal());
  document.getElementById('btn-close-launch-modal')?.addEventListener('click', () => {
    launchModalOpen = false;
    render();
  });
  document.getElementById('ql-adv-details')?.addEventListener('toggle', (e) => {
    launchAdvOpen = Boolean(e.target.open);
  });
  if (launchModalOpen) {
    document.querySelectorAll('.modal input, .modal select, .modal textarea').forEach((inp) => {
      if (!inp.id || inp.id.startsWith('ql-use-req') || inp.id.startsWith('ql-gh-en') || inp.id.startsWith('ql-sccache-nvme')) return;
      inp.addEventListener('input', readLaunchDraftFromDom);
      inp.addEventListener('change', readLaunchDraftFromDom);
    });
  }
  if (sshModal) {
    document.querySelectorAll('.modal input, .modal select, .modal textarea').forEach((inp) => {
      inp.addEventListener('input', readSshdDraftFromDom);
      inp.addEventListener('change', readSshdDraftFromDom);
    });
  }
  document.getElementById('ql-use-req')?.addEventListener('change', (e) => {
    readLaunchDraftFromDom();
    launchDraft.use_requirements = Boolean(e.target.checked);
    render();
  });
  document.getElementById('ql-gh-en')?.addEventListener('change', (e) => {
    readLaunchDraftFromDom();
    launchDraft.gh_enabled = Boolean(e.target.checked);
    render();
  });
  document.getElementById('ql-sccache-nvme')?.addEventListener('change', (e) => {
    readLaunchDraftFromDom();
    launchDraft.sccache_nvme = Boolean(e.target.checked);
    render();
  });
  document.getElementById('btn-ql-preview')?.addEventListener('click', async () => {
    const res = await callTool('spot_launch_instance', buildLaunchToolArgs(false), 'Previewing Spot launch');
    if (res) launchPreview = res;
    render();
  });
  document.getElementById('btn-ql-launch-now')?.addEventListener('click', async () => {
    const res = await callTool('spot_launch_instance', buildLaunchToolArgs(true), 'Launching Spot VM');
    if (res) {
      launchModalOpen = false;
      launchPreview = null;
      activeTab = 'fleet';
      const sshHint = res.ssh_commands?.alias ? ` — SSH: ${res.ssh_commands.alias}` : '';
      setBanner(`Launched ${res.instance?.name} (${res.instance?.external_ip || 'IAP'})${sshHint}`);
      await callTool('spot_instances', {}, '');
    }
  });

  // Fleet & SSH actions
  document.getElementById('btn-refresh-vms')?.addEventListener('click', async () => {
    await callTool('spot_instances', {}, 'Listing instances');
  });
  document.getElementById('chk-select-all-vms')?.addEventListener('change', (e) => {
    const on = Boolean(e.target.checked);
    const deletable = (state?.instances || []).filter(canDeleteVm).map((v) => v.name);
    selectedVmNames = on ? new Set(deletable) : new Set();
    pendingBulkDelete = false;
    render();
  });
  document.querySelectorAll('[data-sel-vm]').forEach((chk) => {
    chk.addEventListener('change', (e) => {
      const name = chk.getAttribute('data-sel-vm');
      if (!name) return;
      if (e.target.checked) selectedVmNames.add(name);
      else selectedVmNames.delete(name);
      pendingBulkDelete = false;
      render();
    });
  });
  document.getElementById('btn-ask-bulk-del')?.addEventListener('click', () => {
    pendingBulkDelete = true;
    render();
  });
  document.getElementById('btn-cancel-bulk-del')?.addEventListener('click', () => {
    pendingBulkDelete = false;
    render();
  });
  document.getElementById('btn-confirm-bulk-del')?.addEventListener('click', async () => {
    const names = [...selectedVmNames];
    if (!names.length || bulkDeleting || busy) return;
    bulkDeleting = true;
    names.forEach((n) => deletingVmNames.add(n));
    render();
    let res = null;
    try {
      res = await callTool('spot_terminate', { names, allow_spot: true, confirm: true, wait: false }, `Deleting ${names.length} Spot VM(s)`);
      if (res) {
        selectedVmNames.clear();
        pendingBulkDelete = false;
        const nDel = res.deleted?.length || names.length;
        const gone = res.already_gone?.length || 0;
        const msg = res.async
          ? `Deletion initiated for ${nDel} VM(s)${gone ? ` (${gone} already gone)` : ''}`
          : `Deleted ${nDel} VM(s)${gone ? ` (${gone} already gone)` : ''}`;
        setBanner(msg);
      }
    } finally {
      bulkDeleting = false;
      names.forEach((n) => deletingVmNames.delete(n));
      render();
    }
    if (res) {
      await callToolSilent('spot_instances', {}, false, 'instances');
      syncStoppingRefresh();
    }
  });
  document.querySelectorAll('[data-ask-del]').forEach((btn) => {
    btn.addEventListener('click', () => {
      pendingDeleteName = btn.getAttribute('data-ask-del') || '';
      render();
    });
  });
  document.querySelectorAll('[data-cancel-del]').forEach((btn) => {
    btn.addEventListener('click', () => {
      pendingDeleteName = '';
      render();
    });
  });
  document.querySelectorAll('[data-confirm-del]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const vmName = btn.getAttribute('data-confirm-del');
      const vmZone = btn.getAttribute('data-del-zone') || undefined;
      if (!vmName || busy || deletingVmNames.has(vmName)) return;
      pendingDeleteName = '';
      deletingVmNames.add(vmName);
      render();
      let res = null;
      try {
        res = await callTool('spot_terminate', { names: [vmName], zone: vmZone, allow_spot: true, confirm: true, wait: false }, `Deleting ${vmName}`);
        if (res) {
          setBanner(res.async ? `Deletion initiated for ${vmName}` : `Deleted ${vmName}`);
        }
      } finally {
        deletingVmNames.delete(vmName);
        render();
      }
      if (res) {
        await callToolSilent('spot_instances', {}, false, 'instances');
        syncStoppingRefresh();
      }
    });
  });

  document.getElementById('btn-sync-ssh-all')?.addEventListener('click', async () => {
    const res = await callTool('spot_ssh_config', { sync_all: true }, 'Syncing ~/.ssh/config');
    if (res) {
      setBanner(`Synced ${res.synced_count || 0} host(s) to ${res.written_to} (Include ensured in ~/.ssh/config)`);
    }
  });
  document.getElementById('btn-sync-registry')?.addEventListener('click', async () => {
    const res = await callTool('spot_host_registry', { action: 'sync' }, 'Syncing hosts.json');
    if (res) setBanner(`Synced ${res.hosts?.length || 0} host(s) to ${res.registry_path}`);
  });
  document.getElementById('btn-sweep-disks')?.addEventListener('click', async () => {
    const res = await callTool('spot_sweep_disks', { confirm: false }, 'Checking orphan disks');
    if (res) diskSweepPreview = res;
    render();
  });
  document.getElementById('btn-sweep-confirm')?.addEventListener('click', async () => {
    const res = await callTool('spot_sweep_disks', { confirm: true }, 'Deleting orphan disks');
    if (res) {
      diskSweepPreview = res;
      setBanner(`Deleted ${res.count} orphan disk(s)`);
    }
  });
  document.getElementById('btn-dismiss-sweep')?.addEventListener('click', () => {
    diskSweepPreview = null;
    render();
  });
  document.getElementById('btn-dismiss-ops-install')?.addEventListener('click', () => {
    opsInstallPreview = null;
    render();
  });

  // SSH / SSHD Modal triggers
  document.querySelectorAll('[data-open-ssh]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const name = btn.getAttribute('data-open-ssh') || '';
      const zone = btn.getAttribute('data-ssh-zone') || undefined;
      const host_ip = btn.getAttribute('data-ssh-ip') || undefined;
      sshModal = { target: name, zone, ip: host_ip, sshInfo: null, sshdPreview: null };
      render();
      const res = await callTool('spot_ssh_config', { name, zone, host_ip }, `Loading SSH config for ${name}`);
      if (res && sshModal && sshModal.target === name) {
        sshModal.sshInfo = res;
        render();
      }
    });
  });
  document.getElementById('btn-open-fleet-sshd')?.addEventListener('click', () => {
    sshModal = { target: 'all', sshInfo: null, sshdPreview: null };
    render();
  });
  document.getElementById('btn-close-ssh-modal')?.addEventListener('click', () => {
    sshModal = null;
    render();
  });
  document.getElementById('btn-write-ssh-config')?.addEventListener('click', async () => {
    if (!sshModal || sshModal.target === 'all') return;
    const res = await callTool(
      'spot_ssh_config',
      { name: sshModal.target, zone: sshModal.zone, host_ip: sshModal.ip || undefined, write_config: true },
      `Writing ~/.ssh/config for ${sshModal.target}`
    );
    if (res && sshModal) {
      sshModal.sshInfo = res;
      setBanner(`Wrote ${res.alias} to ${res.written_to} (Include ensured)`);
    }
  });
  document.getElementById('btn-verify-ssh')?.addEventListener('click', async () => {
    if (!sshModal || sshModal.target === 'all') return;
    const res = await callTool(
      'spot_ssh_config',
      { name: sshModal.target, zone: sshModal.zone, host_ip: sshModal.ip || undefined, verify_ssh: true },
      `Verifying SSH on ${sshModal.target}`
    );
    if (res && sshModal) {
      sshModal.sshInfo = res;
      render();
    }
  });
  document.getElementById('btn-preview-sshd')?.addEventListener('click', async () => {
    if (!sshModal) return;
    const res = await callTool('spot_configure_sshd', buildSshdToolArgs(false), 'Previewing 99-spot-native.conf');
    if (res && sshModal) {
      sshModal.sshdPreview = res;
      render();
    }
  });
  document.getElementById('btn-apply-sshd')?.addEventListener('click', async () => {
    if (!sshModal) return;
    const res = await callTool('spot_configure_sshd', buildSshdToolArgs(true), 'Applying sshd_config.d & reloading sshd');
    if (res && sshModal) {
      sshModal.sshdPreview = res;
      setBanner(`SSHD ${res.status}: configured=${res.configured_count || 0}, failed=${res.failed_count || 0}`);
    }
  });

  document.querySelectorAll('[data-observe-vm]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      opsVmFilter = btn.getAttribute('data-observe-vm') || 'all';
      activeTab = 'ops';
      render();
      syncOpsAutoRefresh();
      opsAutoLoaded = true;
      await pollObservabilityTick();
    });
  });

  // Observability actions
  document.getElementById('ops-window-select')?.addEventListener('change', async (e) => {
    opsWindowMinutes = Number(e.target.value || 30);
    await callTool('spot_ops_telemetry', { instance_name: 'all', window_minutes: opsWindowMinutes }, `Loading ${opsWindowMinutes}m metrics`);
  });
  document.getElementById('ops-refresh-interval')?.addEventListener('change', (e) => {
    opsRefreshSeconds = Number(e.target.value || 0);
    syncOpsAutoRefresh();
    render();
  });
  document.getElementById('ops-live-probe-auto')?.addEventListener('change', (e) => {
    opsLiveProbeAuto = Boolean(e.target.checked);
    render();
    if (opsLiveProbeAuto && activeTab === 'ops' && !opsPollInFlight) {
      pollObservabilityTick();
    }
  });
  document.querySelectorAll('[data-ops-filter]').forEach((btn) => {
    btn.addEventListener('click', () => {
      opsVmFilter = btn.getAttribute('data-ops-filter') || 'all';
      render();
    });
  });
  document.getElementById('btn-refresh-ops')?.addEventListener('click', async () => {
    await callTool('spot_ops_telemetry', { instance_name: 'all', window_minutes: opsWindowMinutes }, 'Refreshing observability');
  });
  document.getElementById('btn-probe-all')?.addEventListener('click', async () => {
    const target = opsVmFilter === 'all' ? 'all' : opsVmFilter;
    const res = await callTool('spot_ops_telemetry', { instance_name: target, live_probe: true }, 'Running Live SSH Probe');
    if (res) setBanner(`Live SSH Probe: ${res.ok_count || 0}/${res.probed_count || 0} host(s) responded`);
  });
  document.querySelectorAll('[data-probe-vm]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const vmName = btn.getAttribute('data-probe-vm') || '';
      const vmZone = btn.getAttribute('data-probe-zone') || undefined;
      if (!vmName) return;
      await callTool('spot_ops_telemetry', { instance_name: vmName, zone: vmZone, live_probe: true }, `Probing ${vmName} via SSH`);
    });
  });
  document.querySelectorAll('[data-logs-vm]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const vmName = btn.getAttribute('data-logs-vm') || '';
      const vmZone = btn.getAttribute('data-logs-zone') || undefined;
      if (!vmName) return;
      await callTool('spot_ops_telemetry', { instance_name: vmName, zone: vmZone, window_minutes: opsWindowMinutes, limit: 15 }, `Loading logs for ${vmName}`);
    });
  });
  document.getElementById('btn-install-ops-fleet')?.addEventListener('click', async () => {
    const res = await callTool('spot_install_ops_agent', { targets: 'all', confirm: false }, 'Checking Ops Agent readiness');
    if (res) opsInstallPreview = res;
    render();
  });
  document.querySelectorAll('[data-install-ops-vm]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const vmName = btn.getAttribute('data-install-ops-vm') || '';
      const vmZone = btn.getAttribute('data-install-ops-zone') || undefined;
      if (!vmName) return;
      const res = await callTool('spot_install_ops_agent', { targets: [vmName], zone: vmZone, confirm: false }, `Checking Ops Agent on ${vmName}`);
      if (res) opsInstallPreview = res;
      render();
    });
  });
  document.getElementById('btn-confirm-install-ops')?.addEventListener('click', async () => {
    const targets = (opsInstallPreview?.targets || []).filter((t) => t.readiness !== 'unsupported_os').map((t) => t.name);
    if (!targets.length) return;
    const res = await callTool('spot_install_ops_agent', { targets, confirm: true }, `Installing Ops Agent on ${targets.length} VM(s)`);
    if (res) {
      opsInstallPreview = res;
      setBanner(`Ops Agent rollout ${res.status}: installed=${res.installed_count}, failed=${res.failed_count}`);
    }
  });

  // Spot Finder actions (auto-query on every filter change!)
  document.querySelectorAll('[data-finder-arch]').forEach((btn) => {
    btn.addEventListener('click', () => {
      finderArch = btn.getAttribute('data-finder-arch') || 'all';
      refreshSpotDeals();
    });
  });
  document.getElementById('deal-search')?.addEventListener('input', (e) => {
    finderQuery = e.target.value;
    render();
  });
  document.getElementById('deal-geo')?.addEventListener('change', (e) => {
    finderGeo = e.target.value;
    finderRegion = '';
    refreshSpotDeals();
  });
  document.getElementById('deal-region')?.addEventListener('change', (e) => {
    finderRegion = e.target.value;
    refreshSpotDeals();
  });
  document.getElementById('deal-vcpu')?.addEventListener('change', (e) => {
    finderMinVcpu = Number(e.target.value || 1);
    refreshSpotDeals();
  });
  document.getElementById('deal-isa')?.addEventListener('change', (e) => {
    finderIsa = e.target.value;
    refreshSpotDeals();
  });
  document.getElementById('deal-ram')?.addEventListener('change', (e) => {
    finderRam = e.target.value;
    refreshSpotDeals();
  });
  document.getElementById('deal-sort')?.addEventListener('change', (e) => {
    finderSort = e.target.value;
    refreshSpotDeals();
  });
  document.getElementById('deal-quota')?.addEventListener('change', (e) => {
    finderCheckQuotas = Boolean(e.target.checked);
    refreshSpotDeals();
  });
  document.querySelectorAll('[data-launch-deal]').forEach((btn) => {
    btn.addEventListener('click', () => {
      openLaunchModal({
        machine_type: btn.getAttribute('data-launch-deal') || '',
        region: btn.getAttribute('data-launch-region') || '',
        disk_type: btn.getAttribute('data-launch-disk') || '',
        arch: btn.getAttribute('data-launch-arch') || '',
      });
    });
  });

  // Billing Tab actions
  document.querySelectorAll('[data-billing-scope]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const nextScope = btn.getAttribute('data-billing-scope') || 'all';
      if (nextScope === billingScope && state?.billing?.scope === nextScope) return;
      billingScope = nextScope;
      render();
      await refreshBillingReport(false, false);
    });
  });
  document.querySelectorAll('[data-billing-view]').forEach((btn) => {
    btn.addEventListener('click', () => {
      billingView = btn.getAttribute('data-billing-view') || 'daily';
      render();
    });
  });
  document.getElementById('billing-month-filter')?.addEventListener('change', (e) => {
    billingMonthFilter = e.target.value || 'recent45';
    render();
  });
  document.getElementById('btn-toggle-billing-settings')?.addEventListener('click', () => {
    billingShowSettings = !billingShowSettings;
    render();
  });
  document.getElementById('btn-open-bq-settings-inline')?.addEventListener('click', () => {
    billingShowSettings = true;
    render();
  });
  document.getElementById('btn-close-billing-settings')?.addEventListener('click', () => {
    billingShowSettings = false;
    render();
  });
  document.getElementById('btn-refresh-billing')?.addEventListener('click', async () => {
    await refreshBillingReport(true, true);
  });
  document.getElementById('btn-save-billing-settings')?.addEventListener('click', async () => {
    const tableVal = document.getElementById('bs-table')?.value.trim() || '';
    const tzVal = document.getElementById('bs-tz')?.value.trim() || 'America/Los_Angeles';
    const ultraAmtVal = Number(document.getElementById('bs-ultra-amt')?.value ?? 100);
    const grantDayRaw = document.getElementById('bs-grant-day')?.value.trim() || '';
    const autopayVal = Number(document.getElementById('bs-autopay-day')?.value ?? 5);
    const ultraEn = Boolean(document.getElementById('bs-ultra-enabled')?.checked);
    const rolloverEn = Boolean(document.getElementById('bs-rollover-enabled')?.checked);
    const res = await callTool(
      'spot_budget',
      {
        action: 'update_billing_settings',
        scope: billingScope,
        billing_export_table: tableVal,
        billing_timezone: tzVal,
        ai_ultra_enabled: ultraEn,
        ai_ultra_monthly_usd: ultraAmtVal,
        ai_ultra_grant_day: grantDayRaw ? Number(grantDayRaw) : null,
        ai_ultra_rollover_enabled: rolloverEn,
        autopay_day: autopayVal,
      },
      'Saving billing settings'
    );
    if (res) {
      billingShowSettings = false;
      setBanner('Billing settings saved');
    }
  });
  if (billingShowSettings) {
    ['bc-name', 'bc-amt', 'bc-start', 'bc-exp'].forEach((id) => {
      document.getElementById(id)?.addEventListener('input', () => {
        billingCreditDraft = {
          name: document.getElementById('bc-name')?.value || '',
          initial_usd: document.getElementById('bc-amt')?.value || '',
          start_date: document.getElementById('bc-start')?.value || '',
          expires_on: document.getElementById('bc-exp')?.value || '',
        };
      });
    });
  }
  document.getElementById('btn-add-manual-credit')?.addEventListener('click', async () => {
    const name = document.getElementById('bc-name')?.value.trim() || 'Rollover Credit';
    const initial_usd = Number(document.getElementById('bc-amt')?.value || 0);
    const start_date = document.getElementById('bc-start')?.value || state?.billing?.today || '';
    const expires_on = document.getElementById('bc-exp')?.value || '';
    if (!(initial_usd > 0)) {
      setBanner('Enter a positive dollar amount for the rollover credit.', true);
      return;
    }
    const res = await callTool(
      'spot_budget',
      {
        action: 'upsert_credit',
        scope: billingScope,
        credit: { name, initial_usd, start_date, expires_on: expires_on || null, active: true },
      },
      `Adding ${name}`
    );
    if (res) {
      billingCreditDraft = { name: '', initial_usd: '', start_date: '', expires_on: '' };
      setBanner(`Added credit "${name}" ($${initial_usd.toFixed(2)})`);
    }
  });
  document.querySelectorAll('[data-del-credit]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const credit_id = btn.getAttribute('data-del-credit') || '';
      if (!credit_id) return;
      const res = await callTool('spot_budget', { action: 'delete_credit', scope: billingScope, credit_id }, 'Removing credit');
      if (res) setBanner('Removed rollover credit entry');
    });
  });
  document.querySelectorAll('[data-toggle-paid]').forEach((btn) => {
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const invoice_month = btn.getAttribute('data-toggle-paid') || '';
      const markPaid = btn.getAttribute('data-next-paid') === '1';
      if (!invoice_month) return;
      const res = await callTool(
        'spot_budget',
        {
          action: markPaid ? 'mark_statement_paid' : 'mark_statement_unpaid',
          invoice_month,
          scope: billingScope,
        },
        markPaid ? `Marking ${invoice_month} paid` : `Marking ${invoice_month} unpaid`
      );
      if (res) setBanner(`Updated payment status for ${invoice_month}`);
    });
  });
  document.querySelectorAll('[data-expand-billing]').forEach((row) => {
    row.addEventListener('click', (e) => {
      if (e.target && e.target.closest && e.target.closest('button')) return;
      const key = row.getAttribute('data-expand-billing') || '';
      if (!key) return;
      if (expandedBillingKeys.has(key)) expandedBillingKeys.delete(key);
      else expandedBillingKeys.add(key);
      render();
    });
  });

  if (activeTab === 'ops') {
    bindChartHoverEvents();
  }
}

function render() {
  const root = document.getElementById('app');
  if (!root) return;
  if (!state) {
    const initBanner = banner.msg
      ? `<div class="banner ${banner.isError ? 'banner-err' : ''}">${esc(banner.msg)}</div>`
      : '<div class="banner">Waiting for Spot Instance Coordinator snapshot...</div>';
    root.innerHTML = `<div class="wrap">${initBanner}</div>`;
    return;
  }

  const prevActive = document.activeElement;
  const focusId = prevActive && prevActive.id ? prevActive.id : '';
  const selStart = prevActive && typeof prevActive.selectionStart === 'number' ? prevActive.selectionStart : null;
  const selEnd = prevActive && typeof prevActive.selectionEnd === 'number' ? prevActive.selectionEnd : null;

  let body = '';
  if (activeTab === 'fleet') body = renderFleetTab();
  else if (activeTab === 'ops') body = renderObservabilityTab();
  else if (activeTab === 'billing') body = renderBillingTab();
  else body = renderSpotFinderTab();

  const errMessages = [];
  if (state.connection_mode === 'live_error' || state.telemetry?.error) {
    errMessages.push(`Live GCP Error: ${state.telemetry?.error || state.health?.error || 'Unable to query GCP'}`);
  } else if (state.health?.status && state.health.status !== 'healthy' && state.health.error) {
    errMessages.push(`Health (${state.health.status}): ${state.health.error}`);
  }
  const ftErr = state.fleet_telemetry?.error;
  const ftErrs = Array.isArray(state.fleet_telemetry?.errors) ? state.fleet_telemetry.errors : [];
  if (ftErr) errMessages.push(`Telemetry Error: ${ftErr}`);
  else if (ftErrs.length) errMessages.push(`Partial Telemetry Error (${ftErrs.length}): ${ftErrs[0]}`);
  const activePollErrs = [...new Set(Object.values(pollErrors).filter(Boolean))]
    .filter((msg) => !errMessages.some((m) => m.includes(msg)));
  if (activePollErrs.length) {
    const retryNote = opsRefreshSeconds > 0 ? ` (retrying in ${opsRefreshSeconds}s)` : '';
    errMessages.push(`Polling Error${retryNote}: ${activePollErrs.join(' · ')}`);
  }

  const bannerHtml = banner.msg
    ? `<div class="banner ${banner.isError ? 'banner-err' : ''}">${esc(banner.msg)}</div>`
    : '';
  const telemetryErrHtml = errMessages.length
    ? `<div class="banner banner-err" id="telemetry-error-banner">${errMessages.map((m) => `<div><b>!</b> ${esc(m)}</div>`).join('')}</div>`
    : '';

  root.innerHTML = `<div class="wrap">${renderHeader()}${bannerHtml}${telemetryErrHtml}${renderTabs()}${body}${renderSshModal()}${renderLaunchModal()}</div>`;
  bindEvents();

  if (focusId) {
    const nextEl = document.getElementById(focusId);
    if (nextEl && typeof nextEl.focus === 'function') {
      nextEl.focus({ preventScroll: true });
      if (selStart !== null && typeof nextEl.setSelectionRange === 'function') {
        try {
          nextEl.setSelectionRange(selStart, selEnd ?? selStart);
        } catch {}
      }
    }
  }
}

parseInitialParams();
app.ontoolresult = (res) => {
  receivedInitialResult = true;
  if (res?.isError) {
    const txt = (res.content || []).map((c) => c.text || '').join(' ');
    setBanner(txt || 'Tool call failed', true);
    return;
  }
  if (res?.structuredContent) {
    mergeDashboardState(res.structuredContent);
    render();
    syncOpsAutoRefresh();
    maybeInitialTelemetryLoad();
    maybeInitialBillingLoad();
  }
};
app.ontoolinput = () => {};
app.onhostcontextchanged = (ctx) => {
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

render();

app.connect()
  .then(async () => {
    if (!receivedInitialResult) {
      await callTool('spot_dashboard', {});
    }
    syncOpsAutoRefresh();
    maybeInitialTelemetryLoad();
    maybeInitialBillingLoad();
  })
  .catch((err) => {
    setBanner(`MCP host connection failed: ${err?.message || String(err)}`, true);
  });
