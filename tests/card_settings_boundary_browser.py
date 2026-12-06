"""Offline Chromium tests for shipped card.js (no HA, network, or equipment).

Run: uv run --no-project --with playwright python tests/card_settings_boundary_browser.py
Set IRRIGATION_BROWSER_CHANNEL=msedge (or chrome) to use an installed browser.

The card settings boundary: YAML never carries zones or timing; the YAML only
selects the entry; the editor renders controls for administrators but never
calls sync_field until the user explicitly saves.
"""
import os
from pathlib import Path
import unittest

from playwright.sync_api import expect, sync_playwright


CARD = Path(__file__).resolve().parents[1] / 'custom_components/uninus_irrigation_control/frontend/card.js'
FIXTURE = '''() => {
  const type = 'custom:uninus-irrigation-card';
  const legacy = Object.freeze({ type, entry_id: 'second', name: '舊卡片名稱', mode: 'independent',
    shared_interval: 999, shared_duration: 999, zones: [{ id: 'stale', name: '舊區名', valve: 'switch.stale' }] });
  const zone = { id: 'z1', name: '實際一區', interval: 27, duration: 72, valve: 'switch.valve', motor: 'switch.motor',
    motor_bound: true, valve_on: true, motor_on: false, switch_entity_id: 'switch.zone', status: 'active',
    enabled: true, phase: 'watering', remaining: 31 };
  const snap = { name: '實際場域', mode: 'linked', phase: 'watering', enabled: true, remaining: 31,
    current_zone_id: 'z1', switch_entity_id: 'switch.master', shared_interval: 37, shared_duration: 81,
    zones: [{...zone, interval: 37, duration: 81}], config_revision: 'fixture-revision-1',
    config_shared_interval: 37, config_shared_duration: 81,
    config_zones: [{id: zone.id, name: zone.name, valve: zone.valve, motor: zone.motor,
      interval: zone.interval, duration: zone.duration}] };
  const entries = [{ entry_id: 'first', name: '第一場域', loaded: false },{ entry_id: 'second', name: '第二場域', loaded: true }];
  const schema = {
    fields: [
      { key: 'name', type: 'text', required: true, label: '場域名稱' },
      { key: 'mode', type: 'select', required: true, label: '模式', options: ['independent', 'linked', 'linked_independent'],
        option_labels: { independent: '獨立模式', linked: '連動模式', linked_independent: '連動-獨立計時' } },
      { key: 'shared_interval', type: 'number', required: true, label: '共用間隔（秒）', min: 0 },
      { key: 'shared_duration', type: 'number', required: true, label: '共用持續（秒）', min: 0 },
    ],
    zone_fields: [
      { key: 'name', type: 'text', required: true, label: '區域名稱' },
      { key: 'valve', type: 'entity', required: true, label: '電磁閥開關', domain: 'switch' },
      { key: 'motor', type: 'entity', required: false, label: '馬達開關（選填）', domain: 'switch' },
      { key: 'interval', type: 'number', required: true, label: '間隔（秒）', min: 0 },
      { key: 'duration', type: 'number', required: true, label: '持續（秒）', min: 0 },
    ],
    mode_option_labels: { independent: '獨立模式', linked: '連動模式', linked_independent: '連動-獨立計時' },
  };
  const calls = { reads: [], services: [], configs: [] };
  const hass = { user: { id: 'admin', is_admin: true }, states: {
    'switch.zone': { state: 'off' }, 'switch.master': { state: 'on' },
    'switch.valve': { state: 'on' }, 'switch.motor': { state: 'off' },
  }, callWS: async msg => {
    calls.reads.push(msg);
    if (msg.type === 'uninus_irrigation_control/list' && Object.keys(msg).length === 1) return structuredClone(entries);
    if (msg.type === 'uninus_irrigation_control/schema' && Object.keys(msg).length === 1) return structuredClone(schema);
    if (msg.type !== 'uninus_irrigation_control/get' || Object.keys(msg).length !== 2) throw Error('unexpected wire');
    if (window.f.failure) throw { code: window.f.failure };
    if (msg.entry_id !== 'second') throw { code: 'not_found' };
    return structuredClone(snap);
  }, callService: async (...args) => {
    calls.services.push(args);
    if (args[1] === 'sync_field') {
      const data = args[2];
      if (data.config_revision !== snap.config_revision) throw { message: 'config_changed' };
      Object.assign(snap, { name: data.name, mode: data.mode, config_zones: structuredClone(data.zones),
        config_shared_interval: data.shared_interval ?? 0, config_shared_duration: data.shared_duration ?? 0,
        shared_interval: data.mode === 'linked' ? data.shared_interval : null,
        shared_duration: data.mode === 'linked' ? data.shared_duration : null,
        config_revision: 'fixture-revision-saved' });
    }
  } };
  const Card = customElements.get('uninus-irrigation-card');
  const mount = (config, container = document.querySelector('main'), flags = {}) => {
    const card = new Card();
    Object.assign(card, flags);
    card.setConfig(config);
    card.hass = hass;
    container.append(card);
    return card;
  };
  const open = config => {
    const editor = Card.getConfigElement();
    editor.addEventListener('config-changed', ev => { calls.configs.push(ev.detail.config); editor.setConfig(ev.detail.config); });
    editor.setConfig(config);
    editor.hass = hass;
    document.querySelector('main').append(editor);
    return editor;
  };
  window.f = { type, legacy, snap, calls, hass, Card, mount, open, failure: null };
}'''


class CardSettingsBoundary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = cls.enterClassContext(sync_playwright())
        channel = os.environ.get('IRRIGATION_BROWSER_CHANNEL')
        cls.browser = playwright.chromium.launch(**({'channel': channel} if channel else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(offline=True)
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(2500)
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.set_content('<main></main>')
        self.page.add_script_tag(path=CARD)
        self.page.evaluate(FIXTURE)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_open_preview_resave_and_hass_refresh_never_write_operational_settings(self):
        page = self.page
        page.evaluate('''() => {
          f.editor = f.open(f.legacy);
          f.card = f.mount(f.legacy, undefined, { preview: true });
        }''')
        expect(page.locator('.master-timer .t')).to_have_text('00:31', timeout=2500)
        page.wait_for_function("() => f.calls.reads.some(m => m.type.endsWith('/list'))")
        page.evaluate('''() => {
          f.editor.setConfig(structuredClone(f.legacy));
          f.card.setConfig({ ...f.legacy, name: '舊配置重存，不是設定變更' });
          f.snap.remaining = 29;
          f.card.hass = { ...f.hass };
        }''')
        expect(page.locator('.master-timer .t')).to_have_text('00:29', timeout=2500)
        self.assertEqual(page.evaluate('f.calls.services'), [])
        self.assertEqual(page.evaluate('f.calls.configs'), [])
        expect(page.locator('.hero-title')).to_have_text('實際場域', timeout=2500)
        expect(page.locator('.step-note')).to_contain_text('00:37', timeout=2500)
        expect(page.locator('.step-note')).to_contain_text('01:21', timeout=2500)

    def test_explicit_selection_and_minimal_save_reopen(self):
        page = self.page
        page.evaluate('() => { f.editor = f.open({type:f.type}); f.card = f.mount({type:f.type}); }')
        editor = page.locator('uninus-irrigation-card-editor')
        select = editor.locator('select[data-field=entry_id]')
        expect(select.locator('option[value=second]')).to_have_count(1, timeout=2500)
        self.assertEqual(page.evaluate('f.calls.configs'), [])
        expect(select).to_have_value('', timeout=2500)
        expect(page.locator('.pill.live')).to_have_text('未設定場域', timeout=2500)
        self.assertEqual(page.evaluate('f.calls.reads'), [{'type': 'uninus_irrigation_control/list'}])
        select.select_option('second')
        saved = {'type': 'custom:uninus-irrigation-card', 'entry_id': 'second'}
        self.assertEqual(page.evaluate('f.calls.configs'), [saved])
        page.evaluate('''() => {
          f.editor.remove(); f.editor = f.open({...f.legacy, ...f.calls.configs[0]});
          f.card.setConfig(f.calls.configs[0]);
        }''')
        expect(select.locator('option[value=second]')).to_have_count(1, timeout=2500)
        expect(select).to_have_value('second', timeout=2500)
        # Explicit editor controls exist for admins, but no data-action attribute
        # may carry a hidden write, and nothing may fire until the user saves.
        expect(editor.locator('[data-action]')).to_have_count(0, timeout=2500)
        expect(editor.locator('.zones-section input').first).to_be_visible(timeout=2500)
        self.assertEqual(page.evaluate('f.calls.services'), [])
        expect(editor).to_contain_text('重新設定', timeout=2500)
        expect(page.locator('.hero-title')).to_have_text('實際場域', timeout=2500)
        self.assertEqual(page.evaluate('f.calls.configs'), [saved])
        self.assertEqual(page.evaluate('f.calls.services'), [])

    def test_explicit_save_fires_sync_field_with_draft_only_on_click(self):
        page = self.page
        page.evaluate('() => { f.editor = f.open({type:f.type, entry_id:"second"}); }')
        editor = page.locator('uninus-irrigation-card-editor')
        section = editor.locator('.zones-section')
        expect(section).to_have_count(1, timeout=2500)
        # Opening and reading the snapshots must never write.
        self.assertEqual(page.evaluate('f.calls.services'), [])
        name = section.locator('input[aria-label="場域名稱"]')
        expect(name).to_have_value('實際場域', timeout=2500)
        expect(section.get_by_role('spinbutton', name='間隔（秒）', exact=True)).to_have_value('27')
        expect(section.get_by_role('spinbutton', name='持續（秒）', exact=True)).to_have_value('72')
        # Editing the draft never writes either.
        name.fill('實際場域更名')
        self.assertEqual(page.evaluate('f.calls.services'), [])
        # Persist only via the explicit save button.
        save = section.get_by_role('button', name='套用場域設定', exact=True)
        expect(editor).to_contain_text('影響所有使用此場域的卡片')
        expect(save).to_be_enabled(timeout=2500)
        save.click()
        page.wait_for_function('() => f.calls.services.length === 1', timeout=2500)
        domain, service, payload = page.evaluate('f.calls.services[0]')
        self.assertEqual((domain, service), ('uninus_irrigation_control', 'sync_field'))
        self.assertEqual(payload['entry_id'], 'second')
        self.assertEqual(payload['config_revision'], 'fixture-revision-1')
        self.assertEqual(payload['name'], '實際場域更名')
        self.assertEqual(payload['mode'], 'linked')
        self.assertEqual(payload['zones'], [{'id': 'z1', 'name': '實際一區', 'valve': 'switch.valve', 'motor': 'switch.motor', 'interval': 27, 'duration': 72}])
        self.assertEqual(payload['shared_interval'], 37)
        self.assertEqual(payload['shared_duration'], 81)
        # One save, one call; a second click without further edits does not resend.
        self.assertEqual(len(page.evaluate('f.calls.services')), 1)
        save2 = section.locator('button.primary')
        expect(save2).to_be_disabled()
        expect(name).to_have_value('實際場域更名')

    def test_stale_draft_keeps_revision_until_explicit_reload(self):
        page = self.page
        page.evaluate('() => { f.editor = f.open(f.legacy); }')
        section = page.locator('.zones-section')
        name = section.get_by_role('textbox', name='場域名稱')
        expect(name).to_have_value('實際場域')
        name.fill('我的草案')
        page.evaluate('''() => {
          f.snap.name = '別人已儲存';
          f.snap.config_revision = 'fixture-revision-new';
          f.snap.config_zones[0].duration = 154;
          f.editor.hass = {...f.hass};
        }''')
        save = section.locator('button.primary')
        save.click()
        self.assertEqual(page.evaluate('f.calls.services[0][2].config_revision ?? null'), 'fixture-revision-1')
        expect(section.locator('.error')).to_contain_text('場域設定已變更')
        expect(name).to_have_value('我的草案')
        expect(save).to_be_disabled()
        self.assertEqual(page.evaluate('f.snap.name'), '別人已儲存')
        section.get_by_role('button', name='重設為已儲存').click()
        expect(name).to_have_value('別人已儲存')
        expect(section.get_by_role('spinbutton', name='持續（秒）', exact=True)).to_have_value('154')
        expect(save).to_be_disabled()
        self.assertEqual(page.evaluate('f.calls.services.length'), 1)
        name.fill('已核對的修改')
        save.click()
        page.wait_for_function("() => f.calls.services.length === 2")
        self.assertEqual(page.evaluate('f.calls.services[1][2].config_revision'), 'fixture-revision-new')

    def test_add_and_validate_zone_stays_in_draft_until_save(self):
        page = self.page
        page.evaluate('() => { f.editor = f.open({type:f.type, entry_id:"second"}); }')
        editor = page.locator('uninus-irrigation-card-editor')
        section = editor.locator('.zones-section')
        expect(section).to_have_count(1, timeout=2500)
        expect(section.locator('.zone-row')).to_have_count(1, timeout=2500)
        # Invalid draft: new zone has no valve -> save is refused without a call.
        section.get_by_role('button', name='＋ 新增區域').click()
        expect(section.locator('.zone-row')).to_have_count(2, timeout=2500)
        save = section.locator('button.primary')
        expect(save).to_be_enabled(timeout=2500)
        save.click()
        self.assertEqual(page.evaluate('f.calls.services'), [])
        expect(section.locator('.error')).to_contain_text('電磁閥未設定實體', timeout=2500)
        # Still keeps the draft: the saved zones are unchanged.
        self.assertEqual(len(page.evaluate('f.calls.services')), 0)

    def test_zone_reorder_buttons_move_rows_and_persist_order_on_save(self):
        page = self.page
        page.evaluate('''() => {
          Object.assign(f.snap, { zones: [], config_zones: [
            { id: 'za', name: 'Alpha', valve: 'switch.valve', motor: null, interval: 10, duration: 20 },
            { id: 'zb', name: 'Beta', valve: 'switch.zone', motor: null, interval: 30, duration: 40 }] });
          f.editor = f.open({ type: f.type, entry_id: "second" });
        }''')
        section = page.locator('.zones-section')
        expect(section.locator('.zone-row')).to_have_count(2, timeout=2500)
        rows = section.locator('.zone-row')
        titles = section.locator('.zone-row .zone-head strong')
        expect(titles.nth(0)).to_contain_text('Alpha')
        expect(rows.nth(0).get_by_role('button', name='上移')).to_be_disabled()
        expect(rows.nth(1).get_by_role('button', name='下移')).to_be_disabled()
        rows.nth(1).get_by_role('button', name='上移').click()
        expect(titles.nth(0)).to_contain_text('Beta')
        expect(titles.nth(1)).to_contain_text('Alpha')
        # Reordering alone never writes; only the explicit save does.
        self.assertEqual(page.evaluate('f.calls.services'), [])
        section.locator('button.primary').click()
        payload = page.evaluate('f.calls.services.map(call => call[2])')[0]
        self.assertEqual([z['id'] for z in payload['zones']], ['zb', 'za'])

    def test_duration_fields_show_human_readable_conversion(self):
        page = self.page
        page.evaluate('() => { f.editor = f.open({ type: f.type, entry_id: "second" }); }')
        section = page.locator('.zones-section')
        # Fixture draft: zone duration 72s; linked mode renders the shared
        # fields with shared duration 81s.
        expect(section.locator('.helper', has_text='1 分 12 秒')).to_have_count(1, timeout=2500)
        expect(section.locator('.helper', has_text='1 分 21 秒')).to_have_count(1)
        duration = section.locator('.zone-row').nth(0).locator('input[aria-label="持續（秒）"]')
        duration.fill('3600')
        expect(section.locator('.helper', has_text='1 小時')).to_have_count(1)

    def test_admin_editor_can_send_test_fault_notification(self):
        page = self.page
        page.evaluate('() => { f.editor = f.open({ type: f.type, entry_id: "second" }); }')
        section = page.locator('.zones-section')
        btn = section.get_by_role('button', name='發送測試通知')
        expect(btn).to_be_visible(timeout=2500)
        btn.click()
        calls = page.evaluate('f.calls.services.map(call => [call[0], call[1], call[2]])')
        self.assertIn(['uninus_irrigation_control', 'test_fault_notification', {'entry_id': 'second'}], calls)
        expect(section).to_contain_text('已發送測試通知', timeout=2500)
        # Service failures surface their message inside the editor.
        page.evaluate('''() => { f.hass.callService = async (...args) => {
            if (args[1] === 'test_fault_notification') throw { message: '故障通知未啟用' };
            f.calls.services.push(args); }; }''')
        btn.click()
        expect(section).to_contain_text('發送失敗：故障通知未啟用', timeout=2500)

    def test_empty_linked_field_can_be_renamed_with_zero_shared_duration(self):
        page = self.page
        page.evaluate('''() => {
          Object.assign(f.snap, { zones: [], config_zones: [], shared_interval: 0, shared_duration: 0,
            config_shared_interval: 0, config_shared_duration: 0 });
          f.editor = f.open(f.legacy);
        }''')
        section = page.locator('.zones-section')
        name = section.get_by_role('textbox', name='場域名稱')
        expect(name).to_have_value('實際場域')
        name.fill('空白場域')
        self.assertEqual(page.evaluate('f.calls.services'), [])
        save = section.locator('button.primary')
        save.click()
        self.assertEqual(page.evaluate('f.calls.services.map(call => call[2])'), [{
            'entry_id': 'second', 'config_revision': 'fixture-revision-1', 'name': '空白場域',
            'mode': 'linked', 'zones': [], 'shared_interval': 0, 'shared_duration': 0,
        }])
        expect(save).to_be_disabled()

    def test_cross_zone_valve_motor_alias_never_dispatches_save(self):
        page = self.page
        page.evaluate('() => { f.editor = f.open(f.legacy); }')
        section = page.locator('.zones-section')
        expect(section.locator('.zone-row')).to_have_count(1)
        section.get_by_role('button', name='＋ 新增區域').click()
        section.locator('.zone-row').nth(1).get_by_role('textbox', name='電磁閥開關').fill('switch.motor')
        section.locator('button.primary').click()
        self.assertEqual(page.evaluate('f.calls.services'), [])
        expect(section.locator('.error')).to_contain_text('同時綁定為電磁閥與馬達')

    def test_explicit_apply_preserves_shared_timing_across_all_modes(self):
        page = self.page
        page.evaluate('() => { f.editor = f.open(f.legacy); }')
        section = page.locator('.zones-section')
        mode = section.get_by_role('combobox', name='模式')
        save = section.locator('button.primary')
        name = section.get_by_role('textbox', name='場域名稱')
        interval = section.get_by_role('spinbutton', name='共用間隔（秒）')
        duration = section.get_by_role('spinbutton', name='共用持續（秒）')
        expect(interval).to_have_value('37')
        interval.fill('53')
        duration.fill('105')
        mode.select_option('linked_independent')
        expect(duration).to_have_count(0)
        self.assertEqual(page.evaluate('f.calls.services'), [])
        save.click()
        first = page.evaluate('f.calls.services[0][2]')
        self.assertEqual((first.get('shared_interval'), first.get('shared_duration')), (53, 105))
        self.assertEqual(first['config_revision'], 'fixture-revision-1')
        expect(save).to_be_disabled()
        mode.select_option('independent')
        name.fill('獨立場域')
        save.click()
        expect(save).to_be_disabled()
        page.evaluate('() => { f.editor.remove(); f.editor = f.open(f.legacy); }')
        expect(mode).to_have_value('independent')
        expect(name).to_have_value('獨立場域')
        mode.select_option('linked')
        expect(interval).to_have_value('53')
        expect(duration).to_have_value('105')
        self.assertEqual(page.evaluate('f.calls.services.length'), 2)
        self.assertEqual(page.evaluate('f.calls.configs'), [])

    def test_linked_shared_motor_is_not_grandfathered_when_switching_to_independent(self):
        page = self.page
        page.evaluate('''() => {
          f.snap.config_zones.push({ ...f.snap.config_zones[0], id: 'z2', valve: 'switch.valve2' });
          f.editor = f.open(f.legacy);
        }''')
        section = page.locator('.zones-section')
        mode = section.get_by_role('combobox', name='模式')
        mode.select_option('independent')
        section.locator('button.primary').click()
        self.assertEqual(page.evaluate('f.calls.services'), [])
        expect(section.locator('.error')).to_contain_text('獨立區域不可共用馬達')

    def test_legacy_snapshot_can_render_dashboard_but_not_offer_unsafe_settings_save(self):
        page = self.page
        page.evaluate('''() => {
          delete f.snap.config_revision;
          delete f.snap.config_zones;
          f.editor = f.open(f.legacy);
          f.card = f.mount(f.legacy, undefined, {preview:true});
        }''')
        expect(page.locator('.hero-title')).to_have_text('實際場域')
        editor = page.locator('uninus-irrigation-card-editor')
        expect(editor).to_contain_text('無法讀取場域設定快照')
        expect(editor.locator('.zones-section')).to_have_count(0)
        self.assertEqual(page.evaluate('f.calls.services'), [])

    def test_older_peer_only_enables_editing_when_shared_timing_is_known(self):
        page = self.page
        page.evaluate('''() => {
          delete f.snap.config_shared_interval;
          delete f.snap.config_shared_duration;
          f.editor = f.open(f.legacy);
          f.card = f.mount(f.legacy);
        }''')
        section = page.locator('.zones-section')
        expect(section.get_by_role('spinbutton', name='共用持續（秒）')).to_have_value('81')
        page.evaluate('''() => {
          Object.assign(f.snap, { mode: 'independent', shared_interval: null, shared_duration: null });
          f.editor.remove();
          f.editor = f.open(f.legacy);
          f.card.hass = {...f.hass};
        }''')
        expect(page.locator('.hero-title')).to_have_text('實際場域')
        expect(page.locator('uninus-irrigation-card-editor').get_by_role('status')).to_contain_text('無法讀取場域設定快照')
        expect(section).to_have_count(0)
        self.assertEqual(page.evaluate('f.calls.services'), [])

    def test_quarantine_guidance_routes_admin_to_native_reconfigure_without_controls(self):
        page = self.page
        page.evaluate('''() => {
          f.failure = 'recovery_required';
          f.editor = f.open(f.legacy);
          f.card = f.mount(f.legacy);
        }''')
        editor = page.locator('uninus-irrigation-card-editor')
        card = page.locator('uninus-irrigation-card')
        for surface in (editor.get_by_role('status'), card.locator('.placeholder')):
            expect(surface).to_contain_text('場域已隔離')
            expect(surface).to_contain_text('裝置與服務 → UNiNUS Irrigation Control → 重新設定')
        expect(editor.locator('.zones-section')).to_have_count(0)
        expect(card.locator('[data-switch-entity]')).to_have_count(0)
        self.assertEqual(page.evaluate('f.calls.services'), [])
        page.evaluate('''() => {
          const member = { ...f.hass, user: { id: 'member', is_admin: false } };
          f.card.hass = member;
          f.editor.hass = member;
        }''')
        expect(card.locator('.placeholder')).to_contain_text('場域尚未載入')
        expect(editor).not_to_contain_text('場域已隔離')
        expect(editor.locator('.zones-section')).to_have_count(0)

    def test_unconfirmed_save_readback_does_not_erase_or_resend_draft(self):
        page = self.page
        page.evaluate('''() => {
          f.hass.callService = async (...args) => { f.calls.services.push(args); };
          f.editor = f.open(f.legacy);
        }''')
        section = page.locator('.zones-section')
        name = section.get_by_role('textbox', name='場域名稱')
        expect(name).to_have_value('實際場域')
        name.fill('我的草案')
        save = section.locator('button.primary')
        save.click()
        expect(section.locator('.error')).to_contain_text('無法確認儲存結果')
        expect(name).to_have_value('我的草案')
        expect(save).to_be_disabled()
        self.assertEqual(page.evaluate('f.calls.services.length'), 1)

    def test_retired_save_does_not_read_back_using_replacement_transport(self):
        page = self.page
        page.evaluate('''() => {
          f.hass.callService = (...args) => {
            f.calls.services.push(args);
            return new Promise(resolve => { f.settle = resolve; });
          };
          f.editor = f.open(f.legacy);
        }''')
        section = page.locator('.zones-section')
        name = section.get_by_role('textbox', name='場域名稱')
        expect(name).to_have_value('實際場域')
        name.fill('原連線草案')
        save = section.locator('button.primary')
        save.click()
        page.wait_for_function('() => Boolean(f.settle)')
        page.evaluate('''() => {
          f.snap.name = '新連線場域';
          f.snap.config_revision = 'replacement';
          f.editor.hass = {...f.hass, callWS: msg => f.hass.callWS(msg)};
        }''')
        expect(name).to_have_value('新連線場域')
        expect(name).to_be_disabled()
        self.assertEqual(page.evaluate("f.calls.reads.filter(m => m.type.endsWith('/get')).length"), 2)
        page.evaluate('() => { f.settle(); }')
        expect(name).to_be_enabled()
        expect(name).to_have_value('新連線場域')
        expect(save).to_be_disabled()
        self.assertEqual(page.evaluate("f.calls.reads.filter(m => m.type.endsWith('/get')).length"), 2)
        self.assertEqual(page.evaluate('f.calls.services.length'), 1)


    def test_native_selector_round_trip_only_persists_entry_id(self):
        page = self.page
        page.evaluate('''() => {
          // Model the official controlled selector: emit without assigning .value.
          customElements.define('ha-selector', class extends HTMLElement {});
          f.editor = f.open(f.legacy);
        }''')
        selector = page.locator('uninus-irrigation-card-editor ha-selector')
        expect(selector).to_have_count(1, timeout=2500)
        page.wait_for_function("() => f.editor.shadowRoot.querySelector('ha-selector')?.value === 'second'")
        self.assertEqual(selector.evaluate('el => el.selector.select.options.map(o => o.value)'), ['first', 'second'])
        selector.evaluate("el => el.dispatchEvent(new CustomEvent('value-changed', {bubbles:true, composed:true, detail:{value:'arbitrary'}}))")
        self.assertEqual(page.evaluate('f.calls.configs'), [])
        expect(selector).to_have_js_property('value', 'second', timeout=2500)
        selector.evaluate("el => el.dispatchEvent(new CustomEvent('value-changed', {bubbles:true, composed:true, detail:{value:'first'}}))")
        self.assertEqual(page.evaluate('f.calls.configs'), [{'type': 'custom:uninus-irrigation-card', 'entry_id': 'first'}])
        expect(selector).to_have_js_property('value', 'first', timeout=2500)
        self.assertEqual(page.evaluate('f.calls.services'), [])

    def test_preview_flags_and_composed_hosts_all_block_switch_service(self):
        page = self.page
        for flags in ({'preview': True}, {'editMode': True}, {}):
            with self.subTest(flags=flags):
                page.evaluate('''flags => {
                  const main = document.querySelector('main'); main.replaceChildren();
                  if (Object.keys(flags).length) { f.card = f.mount(f.legacy, main, flags); return; }
                  // A nested legacy wrapper may not propagate flags. The preview host
                  // remains an ancestor, including through a shadow root and a slot.
                  const dialog = document.createElement('hui-dialog-edit-card');
                  dialog.attachShadow({mode:'open'}).innerHTML = '<div class="element-preview"><slot></slot></div>';
                  main.append(dialog);
                  f.card = f.mount(f.legacy, dialog, { preview: false, editMode: false });
                }''', flags)
                dip = page.get_by_role('switch', name='場域 開關')
                expect(dip).to_be_disabled(timeout=2500)
                dip.dispatch_event('click')
                self.assertEqual(page.evaluate("f.calls.services.filter(([domain]) => domain === 'switch')"), [])

    def test_preview_set_after_render_blocks_retained_click_and_can_return_to_dashboard(self):
        page = self.page
        page.evaluate('() => { f.card = f.mount(f.legacy, undefined, {preview:false, editMode:false}); }')
        dip = page.get_by_role('switch', name='場域 開關')
        expect(dip).to_be_enabled(timeout=2500)
        page.evaluate('''() => {
          const retained = f.card.querySelector('button');
          f.card.preview = true;
          retained.dispatchEvent(new MouseEvent('click', {bubbles:true}));
        }''')
        expect(dip).to_be_disabled(timeout=2500)
        self.assertEqual(page.evaluate("f.calls.services.filter(([domain]) => domain === 'switch')"), [])
        page.evaluate('() => { f.card.preview = false; }')
        dip.click()
        self.assertEqual(page.evaluate('f.calls.services'), [['switch', 'turn_off', {'entity_id': 'switch.master'}]])

    def test_dashboard_controls_and_status_follow_three_snapshot_modes(self):
        page = self.page
        page.evaluate('() => { f.card = f.mount({type:f.type, entry_id:"second"}); }')
        for mode, label, control, service, entity in [
            ('linked', '連動模式', '場域 開關', 'turn_off', 'switch.master'),
            ('linked_independent', '連動-獨立計時', '場域 開關', 'turn_off', 'switch.master'),
            ('independent', '獨立模式', '實際一區 開關', 'turn_on', 'switch.zone'),
        ]:
            with self.subTest(mode=mode):
                page.evaluate('''mode => {
                  f.snap.mode = mode;
                  if (mode !== 'linked') Object.assign(f.snap.zones[0], {interval: 27, duration: 72});
                  f.card.hass = {...f.hass};
                }''', mode)
                expect(page.locator('.hero-title')).to_have_text('實際場域', timeout=2500)
                expect(page.locator('.hero-mode').first).to_have_text(label, timeout=2500)
                expect(page.locator('[data-timer]').first).to_have_text('00:31', timeout=2500)
                expect(page.locator('.badge.on')).to_contain_text('電磁閥', timeout=2500)
                if mode == 'linked_independent':
                    expect(page.locator('.step-meta')).to_contain_text('00:27', timeout=2500)
                    expect(page.locator('.step-meta')).to_contain_text('01:12', timeout=2500)
                    expect(page.locator('.step-note')).to_have_count(0, timeout=2500)
                page.get_by_role('switch', name=control).click()
                self.assertEqual(page.evaluate('f.calls.services.at(-1)'), ['switch', service, {'entity_id': entity}])
        self.assertEqual(page.evaluate('f.calls.services.length'), 3)
        self.assertTrue(page.evaluate("f.calls.reads.every(m => m.type.endsWith('/get') && m.entry_id === 'second')"))

    def mount_linked_fault(self, mode='linked'):
        self.page.evaluate('''mode => {
          // Replay the linked runtime's terminal snapshot independently of HA service results.
          Object.assign(f.snap, { mode, enabled: false, phase: 'error', remaining: 0,
            current_zone_id: 'z1', closure_unconfirmed: true, persistence_unconfirmed: false });
          Object.assign(f.snap.zones[0], { status: 'failed', motor_on: true, valve_on: true });
          f.hass.states['switch.master'].state = 'off';
          f.hass.states['switch.motor'].state = 'on';
          f.hass.states['switch.valve'].state = 'on';
          f.card = f.mount({type:f.type, entry_id:'second'});
        }''', mode)

    def test_disabled_linked_fault_remains_visible_until_authoritative_idle(self):
        page = self.page
        for mode in ('linked', 'linked_independent'):
            with self.subTest(mode=mode):
                page.evaluate('() => { document.querySelector("main").replaceChildren(); }')
                self.mount_linked_fault(mode)
                expect(page.locator('.badge.on', has_text='馬達開')).to_be_visible(timeout=2500)
                self.assertEqual(
                    [page.locator(selector).inner_text() for selector in
                     ('.pill.live', '.master-timer .cap', '.linked-step .step-state')],
                    ['區域未完成', '區域未完成', '未完成'],
                )
                expect(page.locator('.master-timer .t')).to_have_text('—')
                expect(page.locator('[data-timer]')).to_have_count(0)
                expect(page.locator('.master-bar')).to_contain_text('設備關閉未確認')
                expect(page.get_by_role('listitem').locator('.step-state')).to_have_text('未完成')
                expect(page.locator('.round-fault')).to_contain_text('1 區未完成')

                # OFF feedback alone is not evidence that the runtime cleared its fault.
                page.evaluate('''() => {
                  f.hass.states['switch.motor'].state = 'off';
                  f.card.hass = {...f.hass};
                }''')
                expect(page.get_by_text('馬達關', exact=True)).to_be_visible(timeout=2500)
                expect(page.locator('.pill.live')).to_have_text('區域未完成')
                expect(page.get_by_role('listitem').locator('.step-state')).to_have_text('未完成')
                page.evaluate('''() => {
                  Object.assign(f.snap, { phase: 'idle', current_zone_id: null, closure_unconfirmed: false });
                  Object.assign(f.snap.zones[0], { status: 'pending', motor_on: false, valve_on: false });
                  f.hass.states['switch.valve'].state = 'off';
                  f.card.hass = {...f.hass};
                }''')
                expect(page.locator('.pill.live')).to_have_text('閒置', timeout=2500)
                expect(page.locator('.master-timer .cap')).to_have_text('閒置')
                expect(page.get_by_role('listitem').locator('.step-state')).to_have_text('待機')
                expect(page.get_by_text('電磁閥關', exact=True)).to_be_visible()
                expect(page.get_by_role('button', name='重試停止')).to_have_count(0)
        self.assertEqual(page.evaluate('f.calls.services'), [])

    def test_linked_fault_retry_is_explicit_off_only_and_blocked_in_preview(self):
        page = self.page
        self.mount_linked_fault()
        retry = page.get_by_role('button', name='重試停止')
        expect(retry).to_be_enabled(timeout=2500)
        expect(page.get_by_role('switch', name='場域 開關')).to_have_count(0)
        self.assertEqual(page.evaluate('f.calls.services'), [])
        retry.evaluate('''button => {
          f.card.preview = true;
          button.dispatchEvent(new MouseEvent('click', {bubbles: true}));
        }''')
        expect(retry).to_be_disabled()
        self.assertEqual(page.evaluate('f.calls.services'), [])
        page.evaluate('() => { f.card.preview = false; }')
        retry.click()
        self.assertEqual(page.evaluate('f.calls.services'), [['switch', 'turn_off', {'entity_id': 'switch.master'}]])
        expect(page.locator('.pill.live')).to_have_text('區域未完成')
        expect(page.get_by_text('馬達開', exact=True)).to_be_visible()
        page.evaluate('''() => {
          f.hass.states['switch.master'].state = 'unavailable';
          f.card.hass = {...f.hass};
        }''')
        expect(retry).to_be_disabled(timeout=2500)
        retry.dispatch_event('click')
        self.assertEqual(page.evaluate('f.calls.services.length'), 1)

    def test_unknown_entry_and_nonadmin_denial_do_not_show_idle_or_controls(self):
        page = self.page
        page.evaluate('''() => {
          f.editor = f.open({...f.legacy, entry_id:'gone'});
          f.card = f.mount({...f.legacy, entry_id:'gone'});
        }''')
        select = page.locator('uninus-irrigation-card-editor select[data-field=entry_id]')
        expect(select.locator('option[value=second]')).to_have_count(1, timeout=2500)
        expect(select).to_have_value('gone', timeout=2500)
        expect(page.locator('.body')).to_contain_text('場域條目不存在', timeout=2500)
        page.evaluate('''() => {
          f.failure = 'unauthorized';
          f.card.hass = {...f.hass, user:{id:'viewer', is_admin:false}};
          f.card.setConfig(f.legacy);
        }''')
        expect(page.locator('.body')).to_contain_text('沒有權限', timeout=2500)
        expect(page.locator('.pill.live')).not_to_have_text('閒置', timeout=2500)
        expect(page.locator('.hero-mode')).to_have_count(0, timeout=2500)
        expect(page.get_by_role('switch')).to_have_count(0, timeout=2500)
        self.assertEqual(page.evaluate('f.calls.services'), [])
        self.assertEqual(page.evaluate('f.calls.configs'), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
