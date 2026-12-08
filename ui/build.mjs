import esbuild from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';

const res = await esbuild.build({
  entryPoints: ['app.js'],
  bundle: true,
  format: 'iife',
  minify: true,
  write: false,
});

const js = res.outputFiles[0].text.replace(/<\/script/gi, '<\\/script');
const html = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Spot Instance Coordinator</title>
<style>
  :root {
    --bg0: var(--color-background-primary, #0b1220);
    --bg1: var(--color-background-secondary, #131d31);
    --bg2: var(--color-background-tertiary, #1e2d48);
    --fg0: var(--color-text-primary, #f1f5f9);
    --fg1: var(--color-text-secondary, #cbd5e1);
    --fg2: var(--color-text-tertiary, #94a3b8);
    --bd: var(--color-border-primary, #243452);
    --ok: var(--color-text-success, #22c55e);
    --warn: var(--color-text-warning, #f59e0b);
    --err: var(--color-text-danger, #ef4444);
    --info: var(--color-text-info, #38bdf8);
    font-family: var(--font-sans, system-ui, -apple-system, sans-serif);
  }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 12px; background: var(--bg0); color: var(--fg0); font-size: 13px; }
  .wrap { display: flex; flex-direction: column; gap: 11px; max-width: 1120px; margin: 0 auto; }
  .hdr { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
  .hdr h1 { margin: 0; font-size: 16px; display: flex; align-items: center; gap: 8px; }
  .sub { color: var(--fg2); font-size: 12px; }
  .badges { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
  .cmd-bar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .cmd-bar input { flex: 1; min-width: 170px; background: var(--bg1); color: var(--fg0); border: 1px solid var(--bd); border-radius: 6px; padding: 6px 10px; font-size: 12px; }
  .cmd-bar select { background: var(--bg1); color: var(--fg0); border: 1px solid var(--bd); border-radius: 6px; padding: 6px 8px; font-size: 12px; }
  .tabs { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; border-bottom: 1px solid var(--bd); padding-bottom: 8px; }
  .tab-list { display: flex; flex-wrap: wrap; gap: 6px; }
  .tab { cursor: pointer; background: transparent; color: var(--fg2); border: 1px solid transparent; border-radius: 6px; padding: 6px 12px; font-size: 12px; font-weight: 500; }
  .tab-active { background: var(--bg1); color: var(--fg0); border-color: var(--bd); font-weight: 600; }
  .seg { display: inline-flex; border: 1px solid var(--bd); border-radius: 7px; overflow: hidden; background: var(--bg1); }
  .seg-btn { cursor: pointer; background: transparent; color: var(--fg2); border: 0; padding: 6px 11px; font-size: 12px; font-weight: 500; border-right: 1px solid var(--bd); }
  .seg-btn:last-child { border-right: 0; }
  .seg-active { background: #0284c7; color: #fff; font-weight: 600; }
  .banner { padding: 9px 11px; border-radius: 8px; border: 1px solid var(--bd); background: var(--bg1); font-size: 12px; display: flex; flex-direction: column; gap: 6px; min-width: 0; overflow-wrap: anywhere; word-break: break-word; }
  .banner-err { border-color: var(--err); color: var(--err); }
  .banner-warn { border-color: var(--warn); color: var(--warn); }
  .banner-ok { border-color: var(--ok); }
  .kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(158px, 1fr)); gap: 10px; }
  .kpi { background: var(--bg1); border: 1px solid var(--bd); border-radius: 10px; padding: 10px 12px; min-width: 0; }
  .kpi-clickable { cursor: pointer; transition: border-color 0.15s ease; }
  .kpi-clickable:hover { border-color: var(--info); }
  .kpi-label { color: var(--fg2); font-size: 11px; margin-bottom: 4px; text-transform: uppercase; letter-spacing: 0.03em; }
  .kpi-val { font-size: 15px; font-weight: 600; display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px; }
  .kpi-sub { font-size: 11px; color: var(--fg2); font-weight: 400; margin-top: 2px; }
  .sec { display: flex; flex-direction: column; gap: 10px; min-width: 0; }
  .sec-hdr { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
  .sec-hdr > div { min-width: 0; overflow-wrap: anywhere; }
  .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 8px; }
  .form-grid label { display: flex; flex-direction: column; gap: 4px; color: var(--fg2); font-size: 11px; }
  .form-grid input, .form-grid select, .form-grid textarea, textarea.input-area {
    background: var(--bg0); color: var(--fg0); border: 1px solid var(--bd); border-radius: 6px; padding: 6px 8px; font-size: 12px; font-family: inherit;
  }
  textarea.input-area { width: 100%; min-height: 64px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; resize: vertical; }
  .chk { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--fg1); cursor: pointer; }
  .code { background: var(--bg0); border: 1px solid var(--bd); border-radius: 6px; padding: 8px; font-size: 11px; overflow-x: auto; white-space: pre-wrap; overflow-wrap: anywhere; word-break: break-word; max-width: 100%; margin: 4px 0 0; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .serial-tail { max-height: 180px; overflow-y: auto; overflow-wrap: anywhere; word-break: break-word; }
  .log-list { display: flex; flex-direction: column; gap: 6px; margin-top: 6px; max-height: 240px; overflow-y: auto; min-width: 0; }
  .log-entry { background: var(--bg1); border: 1px solid var(--bd); border-radius: 6px; padding: 6px 8px; display: flex; flex-direction: column; gap: 3px; min-width: 0; overflow-wrap: anywhere; word-break: break-word; }
  .log-entry-hdr { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 11px; color: var(--fg2); min-width: 0; }
  .log-entry-msg { font-size: 11px; color: var(--fg1); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; white-space: pre-wrap; overflow-wrap: anywhere; word-break: break-word; }
  .copy-row { display: flex; align-items: center; gap: 6px; background: var(--bg0); border: 1px solid var(--bd); border-radius: 6px; padding: 5px 8px; }
  .copy-row code { flex: 1; font-size: 11px; overflow-x: auto; white-space: nowrap; color: var(--fg0); }
  .copy-chip { cursor: pointer; background: var(--bg2); color: var(--fg1); border: 1px solid var(--bd); border-radius: 5px; padding: 2px 7px; font-size: 11px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .copy-chip:hover { border-color: var(--info); color: var(--fg0); }
  .chart-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
  @media (max-width: 700px) { .chart-grid { grid-template-columns: 1fr; } }
  .chart-card { background: var(--bg1); border: 1px solid var(--bd); border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 5px; position: relative; min-width: 0; }
  .chart-hdr { display: flex; justify-content: space-between; align-items: baseline; font-size: 12px; gap: 8px; flex-wrap: wrap; }
  .chart-legend { display: flex; flex-wrap: wrap; gap: 8px; font-size: 11px; color: var(--fg2); overflow-wrap: anywhere; }
  .chart-body { display: flex; align-items: stretch; gap: 5px; }
  .chart-yaxis { width: 34px; flex-shrink: 0; display: flex; flex-direction: column; justify-content: space-between; text-align: right; font-size: 10px; color: var(--fg2); line-height: 1; padding: 2px 0; user-select: none; }
  .chart-wrap { position: relative; flex: 1; min-width: 0; }
  .chart-svg { width: 100%; height: 112px; display: block; cursor: crosshair; }
  .chart-xaxis { display: flex; justify-content: space-between; font-size: 10px; color: var(--fg2); padding-left: 39px; line-height: 1.1; user-select: none; }
  .chart-tooltip {
    position: absolute; top: 6px; right: 8px; background: rgba(11, 18, 32, 0.94); border: 1px solid var(--info);
    border-radius: 6px; padding: 5px 8px; font-size: 11px; pointer-events: none; z-index: 5; display: none; min-width: 145px; max-width: 240px;
  }
  .chart-tooltip.tip-left { left: 8px; right: auto; }
  .fleet-ops-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(310px, 100%), 1fr)); gap: 10px; }
  .vm-ops-card { background: var(--bg1); border: 1px solid var(--bd); border-radius: 10px; padding: 11px 12px; display: flex; flex-direction: column; gap: 8px; min-width: 0; overflow-wrap: anywhere; }
  .vm-ops-card .table-scroll td, .vm-ops-card .table-scroll code { overflow-wrap: anywhere; word-break: break-word; }
  .vbar-grid { display: flex; align-items: flex-end; gap: 12px; padding: 6px 4px 2px; overflow-x: auto; }
  .vbar-col { display: flex; flex-direction: column; align-items: center; gap: 4px; min-width: 64px; max-width: 104px; flex: 0 0 auto; }
  .vbar-pct { font-size: 11px; font-weight: 600; color: var(--fg0); }
  .vbar-pct-dim { color: var(--fg2); }
  .vbar-track { width: 28px; height: 84px; border-radius: 6px; background: var(--bg2); border: 1px solid var(--bd); display: flex; align-items: flex-end; overflow: hidden; }
  .vbar-fill { width: 100%; border-radius: 0 0 5px 5px; transition: height 0.2s ease; }
  .vbar-label { font-size: 11px; font-weight: 600; color: var(--fg1); text-align: center; overflow-wrap: anywhere; word-break: break-word; }
  .vbar-sub { font-size: 10px; color: var(--fg2); text-align: center; overflow-wrap: anywhere; word-break: break-word; line-height: 1.25; }
  .stat-strip { display: flex; flex-wrap: wrap; gap: 8px 12px; font-size: 11px; color: var(--fg1); background: var(--bg0); border: 1px solid var(--bd); border-radius: 6px; padding: 6px 8px; min-width: 0; overflow-wrap: anywhere; }
  .table-scroll { overflow-x: auto; border: 1px solid var(--bd); border-radius: 8px; background: var(--bg1); max-width: 100%; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--bd); vertical-align: middle; }
  tr:last-child td { border-bottom: 0; }
  th { color: var(--fg2); font-size: 11px; text-transform: uppercase; background: rgba(11, 18, 32, 0.35); }
  @media (max-width: 680px) {
    .fleet-ops-grid { grid-template-columns: minmax(0, 1fr); }
    .table-scroll-cards { overflow-x: visible; border: 0; background: transparent; }
    .fleet-table thead { display: none; }
    .fleet-table tbody { display: flex; flex-direction: column; gap: 8px; }
    .fleet-table tr { display: grid; grid-template-columns: auto 1fr auto; gap: 5px 8px; background: var(--bg1); border: 1px solid var(--bd); border-radius: 8px; padding: 9px 10px; align-items: start; }
    .fleet-table td { border: 0; padding: 1px 0; }
    .fleet-table td[data-col="chk"] { grid-column: 1; grid-row: 1; padding-top: 2px; }
    .fleet-table td[data-col="inst"] { grid-column: 2; grid-row: 1; min-width: 0; }
    .fleet-table td[data-col="status"] { grid-column: 3; grid-row: 1; text-align: right; }
    .fleet-table td[data-col="shape"] { grid-column: 1 / 3; grid-row: 2; min-width: 0; }
    .fleet-table td[data-col="rate"] { grid-column: 3; grid-row: 2; text-align: right; font-weight: 600; }
    .fleet-table td[data-col="ip"] { grid-column: 1 / -1; grid-row: 3; }
    .fleet-table td[data-col="actions"] { grid-column: 1 / -1; grid-row: 4; padding-top: 4px; }
    .finder-table th:nth-child(1), .finder-table td:nth-child(1),
    .finder-table th:nth-child(6), .finder-table td:nth-child(6),
    .finder-table th:nth-child(8), .finder-table td:nth-child(8) { display: none; }
    .finder-table th, .finder-table td { padding: 6px 5px; font-size: 11px; }
  }
  .btn { cursor: pointer; border: 1px solid var(--bd); background: var(--bg2); color: var(--fg0); border-radius: 6px; padding: 5px 10px; font-size: 12px; }
  .btn:hover:not(:disabled) { border-color: var(--info); }
  .btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .btn-sm { padding: 3px 8px; font-size: 11px; }
  .btn-primary { background: #0284c7; border-color: #0284c7; color: #fff; font-weight: 600; }
  .btn-warn { background: rgba(245, 158, 11, 0.16); border-color: var(--warn); color: var(--warn); font-weight: 600; }
  .btn-danger { background: rgba(239, 68, 68, 0.16); border-color: var(--err); color: var(--err); font-weight: 600; }
  .pill { display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: 600; border: 1px solid var(--bd); color: var(--fg1); }
  .pill-ok { color: var(--ok); border-color: var(--ok); }
  .pill-warn { color: var(--warn); border-color: var(--warn); }
  .pill-err { color: var(--err); border-color: var(--err); }
  .pill-info { color: var(--info); border-color: var(--info); }
  .pill-btn { cursor: pointer; background: transparent; }
  .pill-btn-active { background: rgba(56, 189, 248, 0.16); border-color: var(--info); color: var(--fg0); }
  .modal-backdrop { position: fixed; inset: 0; background: rgba(2, 6, 23, 0.78); display: grid; place-items: center; padding: 14px; z-index: 30; overflow-y: auto; }
  .modal { width: min(680px, 100%); background: var(--bg1); border: 1px solid var(--bd); border-radius: 10px; padding: 14px; display: flex; flex-direction: column; gap: 10px; max-height: 92vh; overflow-y: auto; }
  .popover { background: var(--bg1); border: 1px solid var(--info); border-radius: 10px; padding: 12px; display: flex; flex-direction: column; gap: 10px; }
  details.adv { background: var(--bg0); border: 1px solid var(--bd); border-radius: 8px; padding: 8px 10px; }
  details.adv summary { cursor: pointer; font-weight: 600; font-size: 12px; color: var(--fg1); }
  .bulk-bar { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 7px 10px; background: rgba(239, 68, 68, 0.1); border: 1px solid var(--err); border-radius: 8px; }
  .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .credit-bar-track { width: 100%; height: 6px; background: var(--bg2); border-radius: 999px; overflow: hidden; border: 1px solid var(--bd); margin-top: 4px; }
  .credit-bar-fill { height: 100%; background: var(--info); transition: width 0.2s ease; }
  .event-pills { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 3px; }
  .row-expandable { cursor: pointer; }
  .row-expandable:hover td { background: rgba(56, 189, 248, 0.06); }
  .row-reset td { border-top: 1px dashed var(--info); }
  .billing-detail-row td { background: var(--bg0); padding: 8px 12px; }
  .billing-two-col { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
  @media (max-width: 780px) { .billing-two-col { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<div id="app"><div class="sub" style="padding:24px;text-align:center;">Connecting to Spot Instance Coordinator...</div></div>
<script>${js}</script>
</body>
</html>
`;

const outPath = path.resolve(import.meta.dirname, '../plugins/spot-instance/assets/dashboard.html');
fs.mkdirSync(path.dirname(outPath), { recursive: true });
fs.writeFileSync(outPath, html, 'utf8');
console.log(`Bundled ${outPath} (${html.length} bytes)`);
