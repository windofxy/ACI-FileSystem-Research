APP_STYLE = """
:root {
    --app-bg: #11191e;
    --panel: #182228;
    --sidebar: #141d23;
    --line: #2b383f;
    --text: #e8edef;
    --muted: #9aabb3;
    --accent: #f1b874;
}
.body--dark {
    background: var(--app-bg);
    color: var(--text);
    font-family: Inter, "Segoe UI", sans-serif;
}
.nicegui-content { padding: 0; align-items: stretch; }
.sidebar { background: var(--sidebar); padding: 18px 14px; }
.brand { padding: 8px 8px 18px; }
.brand-icon {
    display: grid; place-items: center; width: 42px; height: 42px;
    border: 1px solid #5d4a33; border-radius: 10px; background: #352b22;
    color: var(--accent); font-size: 24px;
}
.brand-title { font-size: 16px; font-weight: 700; }
.brand-subtitle, .muted { color: var(--muted); font-size: 13px; }
.nav-group { margin-bottom: 12px; }
.nav-title { padding: 0 10px 3px; color: var(--muted); font-size: 12px; font-weight: 600; }
.nav-button { color: #c2cfd5; border: 1px solid transparent; border-radius: 7px; min-height: 36px; }
.nav-button .q-icon { font-size: 18px; margin-right: 11px; }
.nav-button.active { color: var(--accent); background: #342c24; border-color: #584633; }
.workbench { width: 100%; max-width: 1680px; margin-inline: auto; padding: 28px clamp(18px, 3vw, 44px) 40px; gap: 20px; }
.page-header { gap: 10px; }
.page-title { font-size: clamp(24px, 3vw, 34px); font-weight: 700; line-height: 1.18; letter-spacing: -.025em; }
.page-description { color: var(--muted); font-size: 14px; }
.menu-button { margin-left: -10px; }
.panel {
    background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
    padding: 16px; min-width: 0;
}
.panel-title { font-size: 16px; font-weight: 650; line-height: 1.35; }
.item-title { font-size: 15px; font-weight: 650; color: var(--accent); }
.archive-path { flex: 1 1 260px; min-width: 180px; }
.query-field { flex: 2 1 190px; min-width: 135px; }
.type-field { flex: 1 1 125px; min-width: 125px; }
.form-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); width: 100%; gap: 14px; }
.inspection-layout {
    display: grid; grid-template-columns: minmax(0, 1.75fr) minmax(285px, 1fr);
    gap: 14px; width: 100%; align-items: start;
}
.q-btn { text-transform: none; font-weight: 600; }
.q-btn.bg-primary .q-btn__content, .q-badge.bg-primary { color: #251a0d !important; }
.q-table__container { background: transparent; }
.q-table th { color: var(--muted); font-size: 12px; font-weight: 650; }
.q-table td { font-size: 13px; }
.q-table td, .q-table th { padding-inline: 9px; }
.entry-table tbody tr { cursor: pointer; }
.entry-table .selected { background: #342c24; }
.entry-table td:not(:first-child) { white-space: normal; overflow-wrap: anywhere; }
.pager { border-top: 1px solid var(--line); padding-top: 4px; }
.metadata { display: grid; gap: 6px 13px; grid-template-columns: minmax(100px, .8fr) minmax(0, 1.2fr); margin: 0; width: 100%; }
.metadata dt { color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.metadata dd { margin: 0; font-size: 12px; overflow-wrap: anywhere; }
.metadata-section { border-top: 1px solid var(--line); }
.metadata-section .q-item { padding-inline: 0; }
.diff-values td { white-space: normal; overflow-wrap: anywhere; }
.event-list tbody td:nth-child(2) { white-space: nowrap; }
.event-links tbody td { white-space: normal; overflow-wrap: anywhere; }
.text-value {
    display: grid; gap: 4px; width: 100%; padding: 9px 0;
    border-top: 1px solid var(--line); overflow-wrap: anywhere;
}
.lua-editor .cm-editor { height: min(72vh, 900px); min-height: 420px; }
.lua-editor .cm-scroller { font-family: "IBM Plex Mono", Consolas, monospace; }
.font-atlas {
    min-height: 180px; height: min(48vh, 480px); border: 1px solid var(--line);
    background-color: #0c1317;
    background-image: conic-gradient(#152026 25%, #0c1317 0 50%, #152026 0 75%, #0c1317 0);
    background-size: 22px 22px;
}
.metrics { width: 100%; gap: 9px; }
.metric { min-width: 98px; flex: 1; gap: 1px; padding: 11px 14px; border: 1px solid var(--line); border-radius: 8px; background: var(--panel); }
.metric-value { font-size: 20px; font-weight: 650; font-variant-numeric: tabular-nums; }
.operation-card, .picker-card { background: var(--panel); border: 1px solid var(--line); width: min(100%, 500px); }
.picker-card { width: min(100%, 680px); }
@media (max-width: 1080px) {
    .inspection-layout { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 610px) {
    .form-grid { grid-template-columns: minmax(0, 1fr); }
    .workbench { padding: 16px 12px 28px; }
    .panel { padding: 12px; }
}
"""
