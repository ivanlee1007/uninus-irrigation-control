"""Chromium regression for the shipped Lovelace bundle; no HA network or relays.

Run with Playwright installed and Chromium available. Set IRRIGATION_BROWSER_CHANNEL
(e.g. chrome) to use an existing browser instead of Playwright's default Chromium.
"""
import os
from pathlib import Path
import unittest

from playwright.sync_api import expect, sync_playwright


CARD = Path(__file__).resolve().parents[1] / 'custom_components/uninus_irrigation_control/frontend/card.js'


class CardFlowTest(unittest.TestCase):
    def setUp(self):
        self.play = self.enterContext(sync_playwright())
        channel = os.environ.get('IRRIGATION_BROWSER_CHANNEL')
        self.browser = self.play.chromium.launch(**({'channel': channel} if channel else {}))
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page(viewport={'width': 1100, 'height': 1100}, reduced_motion='reduce')
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.set_content('<style>body{margin:0}main{width:900px}</style><main></main>')
        self.page.add_script_tag(path=CARD)
        self.page.evaluate('''() => {
          const c=document.createElement('uninus-irrigation-card');
          const names=['北側育苗床','中央苗床 A','東側滴灌區','遮陰苗床 B'];
          const zones=names.map((name,i)=>({id:`z${i}`,name,valve:`switch.valve_${i}`,
            motor:i===2?null:`switch.motor_${i}`,interval:30,duration:60}));
          const states={'switch.field':{state:'on'}};
          zones.forEach((z,i)=>{
            states[`switch.zone_${i}`]={state:i===1?'on':'off'};
            states[z.valve]={state:i===1?'on':'off'};
            if(z.motor)states[z.motor]={state:i===1?'on':'off'};
          });
          const cfg={entry_id:'scenario',name:'第一場育苗區',mode:'linked',zones,shared_interval:30,shared_duration:60};
          const snap={...cfg,enabled:true,phase:'watering',remaining:47,current_zone_id:'z1',switch_entity_id:'switch.field',
            zones:zones.map((z,i)=>({...z,motor_bound:!!z.motor,valve_on:i===1,motor_on:i===1&&!!z.motor,
              status:['done','active','pending','pending'][i]}))};
          window.fixture={c,cfg,snap,states,calls:[]};
          const hass={states, callWS:async msg=>{
            if(msg.type!=='uninus_irrigation_control/get'||msg.entry_id!==fixture.cfg.entry_id)throw Error('unexpected read');
            return structuredClone(fixture.snap);
          }, callService:async (...args)=>{fixture.calls.push(args)}};
          fixture.hass=hass;
          window.refresh=()=>{c.hass={...fixture.hass,states:{...states}}};
          c.setConfig(cfg);document.querySelector('main').append(c);refresh();
        }''')
        expect(self.page.get_by_text('第一場育苗區')).to_be_visible()

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_linked_layout_reflows_inside_fixed_viewport(self):
        page = self.page
        expect(page.locator('.master-timer .t')).to_have_text('00:47')
        expect(page.get_by_role('progressbar', name='本區倒數進度')).to_have_attribute('aria-valuenow', '47')
        expect(page.locator('.linked-step.active')).to_contain_text('中央苗床 A')
        for width, columns in [(280,1),(320,1),(445,1),(500,2),(600,2),(650,3),(900,4)]:
            actual = page.evaluate('''width=>{
              document.querySelector('main').style.width=width+'px';
              const c=document.querySelector('.card');const items=[...c.querySelectorAll('.linked-step')];
              const top=items[0].getBoundingClientRect().top;
              const r=c.getBoundingClientRect();
              return [items.filter(i=>Math.abs(i.getBoundingClientRect().top-top)<1).length,
                [...c.querySelectorAll('button,.linked-step,.master-timer,.n,.st,.m')].every(e=>{
                   const b=e.getBoundingClientRect();return b.left>=r.left-.5&&b.right<=r.right+.5&&e.scrollWidth<=e.clientWidth+1;
                })];
            }''', width)
            self.assertEqual(actual, [columns, True], width)
        expect(page.locator('.linked-step.done')).to_have_css('background-color', 'rgb(238, 250, 241)')
        expect(page.locator('.linked-step.active')).to_have_css('border-top-color', 'rgb(245, 217, 165)')

    def test_countdown_updates_without_remount_then_pause_fault_and_idle(self):
        page = self.page
        expect(page.locator('.master-timer .t')).to_have_text('00:47')
        expect(page.locator('.linked-step.active .st')).to_have_text('00:47')
        knob = page.get_by_role('switch', name='場域 開關')
        knob.focus()
        page.evaluate("()=>{window.original=document.activeElement;fixture.snap.remaining=46;refresh()}")
        expect(page.locator('.master-timer .t')).to_have_text('00:46')
        expect(page.locator('.linked-step.active .st')).to_have_text('00:46')
        expect(page.get_by_role('progressbar', name='本區倒數進度')).to_have_attribute('aria-valuenow', '46')
        self.assertTrue(page.evaluate('()=>original===document.activeElement'))
        page.keyboard.press('Space')
        self.assertEqual(page.evaluate("()=>fixture.calls.filter(c=>c[0]==='switch')"), [['switch','turn_off',{'entity_id':'switch.field'}]])
        page.evaluate("""()=>{Object.assign(fixture.snap,{phase:'pause',remaining:18});fixture.snap.zones[1].status='done';refresh()}""")
        expect(page.locator('.master-timer .t')).to_have_text('00:18')
        expect(page.locator('.master-timer .cap')).to_have_text('下一區倒數')
        expect(page.get_by_role('progressbar')).to_have_attribute('aria-valuenow','18')
        expect(page.locator('.linked-step.active')).to_have_count(0)
        page.evaluate("""()=>{Object.assign(fixture.snap,{current_zone_id:'z3'});fixture.snap.zones[2].status='failed';fixture.snap.zones[3].status='done';refresh()}""")
        expect(page.locator('.master-timer .cap')).to_have_text('下輪倒數')
        expect(page.get_by_role('progressbar')).to_have_attribute('aria-valuenow','18')
        expect(page.locator('.linked-step').nth(2)).to_contain_text('未完成')
        page.evaluate("""()=>{Object.assign(fixture.snap,{phase:'error',remaining:90,current_zone_id:'z3'});fixture.snap.zones[3].status='failed';refresh()}""")
        expect(page.locator('.master-timer .t')).to_have_text('—')
        expect(page.locator('.master-timer .cap')).to_have_text('區域未完成')
        expect(page.locator('.linked-step').nth(3)).to_contain_text('未完成')
        page.evaluate("""()=>{Object.assign(fixture.snap,{phase:'idle',enabled:false,current_zone_id:null});fixture.snap.zones.forEach(z=>z.status='pending');fixture.states['switch.field']={state:'off'};refresh()}""")
        expect(knob).to_have_attribute('aria-checked','false')
        expect(page.get_by_role('progressbar')).to_have_attribute('aria-valuenow','0')
        knob.click()
        self.assertEqual(page.evaluate("()=>fixture.calls.filter(c=>c[0]==='switch').at(-1)"), ['switch','turn_on',{'entity_id':'switch.field'}])

    def test_sprout_icon_replaces_active_number_only_while_watering(self):
        page = self.page
        badge = page.locator('.linked-step.active .sprout-badge')
        expect(badge).to_have_count(1)
        expect(badge.locator('.sb-sprout')).to_have_text('🌱')
        expect(badge.locator('.sb-drop')).to_have_count(1)
        expect(badge.locator('.sb-splash')).to_have_count(1)
        # Reduced motion (this page's default) keeps the icon static.
        self.assertEqual(page.evaluate(
            "()=>getComputedStyle(document.querySelector('.sprout-badge .sb-drop')).animationName"), 'none')
        page.emulate_media(reduced_motion='no-preference')
        self.assertNotEqual(page.evaluate(
            "()=>getComputedStyle(document.querySelector('.sprout-badge .sb-drop')).animationName"), 'none')
        page.emulate_media(reduced_motion='reduce')
        # Non-watering active phases keep the plain sequence number.
        page.evaluate("()=>{fixture.snap.phase='valve_opening';refresh()}")
        expect(badge).to_have_count(0)
        expect(page.locator('.linked-step.active .num')).to_have_text('02')
        # Watering resumes the icon.
        page.evaluate("()=>{fixture.snap.phase='watering';refresh()}")
        expect(badge).to_have_count(1)

    def test_independent_keeps_zone_switches_timing_and_palette(self):
        page = self.page
        page.evaluate("""()=>{fixture.cfg={...fixture.cfg,mode:'independent'};fixture.snap={...fixture.snap,mode:'independent',zones:fixture.snap.zones.map((z,i)=>({...z,enabled:i===1,phase:i===1?'watering':'idle',remaining:i===1?47:0,switch_entity_id:`switch.zone_${i}`}))};fixture.c.setConfig(fixture.cfg);refresh()}""")
        expect(page.get_by_role('switch')).to_have_count(4)
        expect(page.get_by_role('progressbar')).to_have_count(0)
        expect(page.locator('.zone.is-watering')).to_have_css('border-top-color','rgb(191, 228, 210)')
        expect(page.locator('.zone.is-watering .z-timer .t')).to_have_text('00:47')
        page.get_by_role('switch',name='北側育苗床 開關').click()
        self.assertEqual(page.evaluate("()=>fixture.calls.filter(c=>c[0]==='switch')"), [['switch','turn_on',{'entity_id':'switch.zone_0'}]])
        expect(page.locator('.zone').nth(2)).to_contain_text('馬達未綁定')
        expect(page.locator('.zone .m .v').first).to_have_text('00:30')
        expect(page.locator('.independent-summary')).to_contain_text('1 區正在澆灌')


    def test_linked_independent_uses_each_zones_timing_and_labels(self):
        page = self.page
        page.evaluate("""()=>{
          const cfg = {...fixture.cfg, mode:'linked_independent',
            zones: fixture.cfg.zones.map((z,i)=>({...z, interval: 45 + i*5, duration: 90 + i*10}))};
          const snap = {...fixture.snap, ...cfg, mode:'linked_independent', enabled:true, phase:'watering', remaining:40,
            current_zone_id: cfg.zones[0].id, shared_interval: null, shared_duration: null,
            zones: cfg.zones.map((z,i)=>({...z, motor_bound: !!z.motor, valve_on: i===0, motor_on: i===0 && !!z.motor,
              status: i===0 ? 'active' : 'pending'}))};
          fixture.cfg = cfg; fixture.snap = snap; fixture.c.setConfig(cfg); refresh();
          return 'ok';
        }""")
        expect(page.locator('.hero .pill.hero-mode', has_text='連動-獨立計時')).to_be_visible()
        expect(page.locator('.master-timer .t')).to_have_text('00:40')
        expect(page.locator('.master-timer .cap')).to_have_text('灑水剩餘')
        expect(page.get_by_role('progressbar', name='本區倒數進度')).to_have_attribute('aria-valuemax', '90')
        expect(page.get_by_role('progressbar', name='本區倒數進度')).to_have_attribute('aria-valuenow', '40')
        self.assertAlmostEqual(page.evaluate("()=>parseFloat(document.querySelector('.countdown-fill').style.width)"), 44.44, places=1)
        # timing is annotated per zone inside each step, not once on the field panel
        expect(page.locator('.step-note')).to_have_count(0)
        steps = page.locator('.linked-step')
        expect(steps.first).to_contain_text('間隔')
        expect(steps.first).to_contain_text('00:45')
        expect(steps.first).to_contain_text('持續')
        expect(steps.first).to_contain_text('01:30')
        expect(steps.last).to_contain_text('01:00')
        expect(steps.last).to_contain_text('02:00')
        expect(steps.last).not_to_contain_text('00:45')
        expect(page.locator('.linked-step').nth(2)).to_contain_text('00:55')
        expect(page.locator('.master-stage')).to_contain_text('第 1 / 4 區')
        expect(page.locator('.linked-step.active')).to_contain_text('北側育苗床')

    def test_linked_independent_tick_patches_fill_and_aria(self):
        page = self.page
        page.evaluate("""()=>{
          const cfg = {...fixture.cfg, mode:'linked_independent',
            zones: fixture.cfg.zones.map((z,i)=>({...z, interval: 30, duration: 60}))};
          const snap = {...fixture.snap, ...cfg, mode:'linked_independent', enabled:true, phase:'pause', remaining:18,
            current_zone_id: cfg.zones[1].id, shared_interval: null, shared_duration: null,
            zones: cfg.zones.map((z,i)=>({...z, motor_bound: !!z.motor, valve_on: i===1, motor_on: i===1 && !!z.motor,
              status: i===0 ? 'done' : i===1 ? 'active' : 'pending'}))};
          fixture.cfg = cfg; fixture.snap = snap; fixture.c.setConfig(cfg); refresh();
          return 'ok';
        }""")
        expect(page.get_by_role('progressbar', name='本區倒數進度')).to_have_attribute('aria-valuenow', '18')
        expect(page.get_by_role('progressbar', name='本區倒數進度')).to_have_attribute('aria-valuemax', '30')
        page.evaluate("()=>{fixture.snap.remaining=12; refresh(); return 'ok';}")
        expect(page.get_by_role('progressbar', name='本區倒數進度')).to_have_attribute('aria-valuenow', '12')
        self.assertAlmostEqual(page.evaluate("()=>parseFloat(document.querySelector('.countdown-fill').style.width)"), 40.0, places=1)
        page.evaluate("()=>{ fixture.snap.zones[1].status='done'; fixture.snap.zones[2].status='active'; fixture.snap.current_zone_id='z2'; refresh(); return 'ok'; }")
        expect(page.get_by_role('progressbar', name='本區倒數進度')).to_have_attribute('aria-valuenow', '12')

    def test_editor_mode_switch_reveals_shared_timing_immediately(self):
        page = self.page
        editor = self.open_admin_editor()
        mode = editor.get_by_role('combobox', name='模式')
        shared = editor.get_by_role('spinbutton', name='共用間隔（秒）')
        expect(shared).to_have_value('3600')
        mode.select_option('independent')
        expect(shared).to_have_count(0)
        expect(editor.get_by_role('spinbutton', name='間隔（秒）', exact=True).first).to_have_value('27')
        mode.select_option('linked')
        expect(shared).to_have_value('3600')
        expect(editor.get_by_role('spinbutton', name='共用持續（秒）')).to_have_value('81')
        # Zone-specific timing stays editable and retains its own draft value.
        expect(editor.get_by_role('spinbutton', name='間隔（秒）', exact=True).first).to_have_value('27')
        self.assertEqual(page.evaluate('() => [f.calls.configs, f.calls.services]'), [[], []])

    def test_editor_zone_name_edit_does_not_overwrite_field_name(self):
        page = self.page
        editor = self.open_admin_editor()
        zone_name = editor.get_by_role('textbox', name='區域名稱')
        field_name = editor.get_by_role('textbox', name='場域名稱')
        zone_name.fill('雨後區域')
        expect(field_name).to_have_value('第一場育苗區')
        self.assertEqual(page.evaluate('() => [f.calls.configs, f.calls.services]'), [[], []])
        field_name.fill('午後場域')
        expect(zone_name).to_have_value('雨後區域')
        editor.get_by_role('button', name='套用場域設定', exact=True).click()
        expect(editor.get_by_role('button', name='套用場域設定', exact=True)).to_be_disabled()
        saved = page.evaluate('() => f.calls.services')
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0][:2], ['uninus_irrigation_control', 'sync_field'])
        self.assertEqual((saved[0][2]['name'], saved[0][2]['zones'][0]['name']), ('午後場域', '雨後區域'))
        self.assertEqual(page.evaluate('() => f.calls.configs'), [])

    def open_admin_editor(self):
        from card_settings_boundary_browser import FIXTURE

        self.page.evaluate(FIXTURE)
        self.page.evaluate('''() => {
            f.snap.name = '第一場育苗區';
            f.snap.shared_interval = f.snap.config_shared_interval = 3600;
            f.open({type: f.type, entry_id: 'second'});
        }''')
        editor = self.page.locator('uninus-irrigation-card-editor')
        expect(editor.get_by_role('button', name='套用場域設定', exact=True)).to_be_disabled()
        return editor

    def test_retired_websocket_read_does_not_restore_a_detached_card(self):
        page = self.page
        page.evaluate('''()=>{
          const {c,hass,states}=fixture;
          c.hass={...hass,callWS:()=>new Promise(resolve=>{window.oldRead=resolve})};
        }''')
        page.wait_for_function('()=>typeof oldRead==="function"')
        page.evaluate('''()=>{
          const {c,hass}=fixture;
          const stale=structuredClone(fixture.snap);
          stale.remaining=99;
          c.remove();
          fixture.snap.remaining=12;
          c.hass=hass;
          document.querySelector('main').append(c);
          oldRead(stale);
        }''')
        expect(page.locator('.master-timer .t')).to_have_text('00:12')


if __name__ == '__main__':
    unittest.main(verbosity=2)
