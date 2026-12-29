"""Dev-only CN sortie protection. All actions operate on in-memory frames and config."""
import copy
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import Mock, call, patch

import numpy as np
from PIL import Image

if __name__ == '__main__':
    from _offline_env import prepare_standalone

    prepare_standalone()

if __package__:
    from .game_samples import LIBRARY
else:
    from game_samples import LIBRARY

from module.campaign.campaign_base import CampaignBase
from module.campaign.gems_farming import GemsCampaignOverride, GemsEmotion, GemsFarming
from module.campaign.run import CampaignRun
from module.combat.emotion import Emotion
from module.config.config import AzurLaneConfig, TaskEnd, name_to_function
from module.exception import CampaignEnd, RequestHumanTakeover, ScriptEnd
from module.handler.assets import POPUP_CANCEL, POPUP_CONFIRM
from module.handler.low_emotion import is_low_emotion
from module.map.assets import WITHDRAW


def screen(name):
    with Image.open(LIBRARY / (name + '.png')) as image:
        return np.array(image)


def campaign(*frames, cls=CampaignBase, **options):
    obj = object.__new__(cls)
    obj.MAP = NS(spawn_data=[dict(battle=6, boss=1)])
    obj.interval_timer = {}
    obj.config = NS(SERVER='cn', Emotion_Mode='calculate', Campaign_Use2xBook=False,
                    Retirement_RetireMode='enhance', task_delay=Mock(), task_stop=AzurLaneConfig.task_stop)
    vars(obj.config).update(options)
    screens = iter(frames)

    def advance():
        obj.device.image = screen(next(screens))

    obj.device = NS(image=screen('check_emotion'), click=Mock(), screenshot=Mock(side_effect=advance),
                    screenshot_interval_set=Mock(), stuck_record_add=Mock(), stuck_record_clear=Mock())
    return obj


class TestMoralePopup(unittest.TestCase):
    def test_withdraw_only_after_map_click_and_verified_question(self):
        for cls in (CampaignBase, GemsCampaignOverride):
            for change in ('ship', 'disabled'):
                obj = campaign('check_emotion', 'check_map', 'check_withdraw', 'page_campaign',
                               cls=cls, GemsFarming_ChangeVanguard=change, Emotion_Mode='calculate_ignore')
                with self.assertRaises(TaskEnd):
                    obj.auto_search_moving()
                self.assertEqual(obj.device.click.call_args_list,
                                 [call(POPUP_CANCEL), call(WITHDRAW), call(POPUP_CONFIRM)])
                obj.config.task_delay.assert_called_once_with(minute=54)
                obj.device.screenshot_interval_set.assert_called_once_with()

    def test_never_confirm_unexpected_dialog(self):
        for frames in [('check_withdraw',), ('check_map', 'check_maintenance'),
                       ('check_map', 'check_reconnect'), ('check_map', 'check_emotion_one')]:
            obj = campaign()

            def replay(**kwargs):
                for name in frames:
                    obj.device.image = screen(name)
                    yield obj.device.image

            obj.loop = replay
            with self.subTest(frames=frames), self.assertRaises(RequestHumanTakeover):
                obj.handle_combat_low_emotion()
            self.assertNotIn(call(POPUP_CONFIRM), obj.device.click.call_args_list)
            obj.config.task_delay.assert_called_once()

    def test_late_popup_cannot_be_accepted_by_other_handlers(self):
        for source in ('AUTO_SEARCH_COMBAT_EXECUTE', 'COMBAT_STATUS', 'WITHDRAW', 'UI_ADDITIONAL'):
            obj = campaign('page_campaign', Campaign_Use2xBook=True)
            with self.subTest(source=source), self.assertRaises(TaskEnd):
                obj.handle_popup_confirm(source)
            obj.config.task_delay.assert_called_once_with(minute=96)
            obj.device.click.assert_called_once_with(POPUP_CANCEL)

    def test_wrapped_warning_and_non_warning(self):
        for y in (314, 350):
            image = screen('check_emotion_short')
            image[y:y + 26] = 0
            self.assertTrue(is_low_emotion(image))
        for name in ('check_maintenance', 'check_reconnect', 'check_withdraw', 'check_tactical_done'):
            self.assertFalse(is_low_emotion(screen(name)))

    def test_real_scheduler_runs_another_task_without_mutating_settings(self):
        obj = campaign('page_campaign')
        cfg = obj.config = AzurLaneConfig('template')
        original = cfg.read_file('template')
        now = datetime.now().replace(microsecond=0)
        for task in original.values():
            if 'Scheduler' in task:
                task['Scheduler'].update(Enable=False, NextRun=now + timedelta(hours=1))
        for name in ('Main3', 'Commission'):
            original[name]['Scheduler'].update(Enable=True, NextRun=now - timedelta(hours=1))
        for name in ('Research', 'Reward'):
            original[name]['Scheduler']['Enable'] = True
        original['Main3']['Campaign']['Use2xBook'] = False
        cfg.read_file = Mock(side_effect=lambda *a: copy.deepcopy(original))
        cfg.write_file = Mock()
        cfg.task = name_to_function('Main3')
        cfg.load()
        cfg.bind(cfg.task)
        with self.assertRaises(TaskEnd):
            obj.handle_combat_low_emotion()
        cfg.write_file.assert_called_once()
        self.assertEqual(cfg.get_next().command, 'Commission')
        self.assertGreaterEqual(cfg.data['Main3']['Scheduler']['NextRun'], now + timedelta(minutes=54))
        self.assertEqual(cfg.data['Main3']['Emotion'], original['Main3']['Emotion'])
        self.assertEqual(cfg.data['Main3']['StopCondition'], original['Main3']['StopCondition'])
        self.assertEqual(cfg.data['Event2'], original['Event2'])


class TestFormation(unittest.TestCase):
    def test_reversed_fleet_waits_on_same_slot_as_combat(self):
        for order, displayed, role in [('fleet1_mob_fleet2_boss', 1, 1), ('fleet1_all_fleet2_standby', 1, 1),
                                       ('fleet1_boss_fleet2_mob', 2, 1), ('fleet1_standby_fleet2_all', 2, 1),
                                       ('fleet1_boss_fleet2_mob', 1, 2)]:
            obj = campaign(Fleet_FleetOrder=order, FLEET_2=3, Campaign_UseFleetLock=True,
                           EnemyPriority_EnemyScaleBalanceWeight='S1_enemy_first')
            obj.fleet_show_index = displayed
            self.assertEqual(obj.get_fleet_current_index(), role)
            obj.show_fleet = Mock()
            obj.goto = Mock(side_effect=CampaignEnd)
            obj.emotion.wait = Mock()
            with self.subTest(order=order, displayed=displayed), self.assertRaises(CampaignEnd):
                obj.clear_chosen_enemy('A1')
            obj.emotion.wait.assert_called_once_with(fleet_index=displayed)

    def test_charges_and_forecast_follow_formation_and_book(self):
        # Fleet IDs 6 and 3 occupy slots 1 and 2. The UI displays the slot.
        for order, expected in [('fleet1_mob_fleet2_boss', (6, 1)), ('fleet1_boss_fleet2_mob', (1, 6)),
                                ('fleet1_all_fleet2_standby', (7, 0)), ('fleet1_standby_fleet2_all', (0, 7))]:
            for book, cost in [(False, 2), (True, 4)]:
                cfg = NS(Fleet_Fleet1=6, Fleet_Fleet2=3, Fleet_FleetOrder=order, Emotion_Mode='calculate',
                         Campaign_Use2xBook=book, set_record=Mock())
                emotion = Emotion(cfg)
                for i, fleet in enumerate(emotion.fleets, 1):
                    setattr(cfg, fleet.value_name, 70)
                    setattr(cfg, f'Emotion_Fleet{i}Record', datetime.now())
                    setattr(cfg, f'Emotion_Fleet{i}Recover', 'not_in_dormitory')
                    setattr(cfg, f'Emotion_Fleet{i}Oath', False)
                    fleet.get_recovered = Mock(return_value=datetime.now() - timedelta(minutes=1))
                with self.subTest(order=order, book=book):
                    emotion.check_reduce(7)
                    for fleet, battles in zip(emotion.fleets, expected):
                        fleet.get_recovered.assert_called_once_with(battles * cost)
                    emotion.map_is_2x_book = book
                    emotion.reduce(2)
                    cfg.set_record.assert_called_with(Emotion_Fleet1Value=70, Emotion_Fleet2Value=70 - cost)

    def test_fixed_vanguard_waits_instead_of_changing_the_flagship(self):
        cfg = NS(GemsFarming_ChangeVanguard='disabled', Emotion_Fleet1Recover='not_in_dormitory',
                 Emotion_Fleet1Oath=False, Emotion_Fleet1Control='prevent_red_face',
                 Emotion_Fleet1Value=4, Emotion_Fleet1Record=datetime.now(),
                 set_record=Mock(), task_delay=Mock())
        with self.assertRaises(ScriptEnd):
            GemsEmotion(cfg).wait(fleet_index=1)
        cfg.task_delay.assert_called_once()

        for change, exception in [('disabled', ScriptEnd), ('ship', CampaignEnd)]:
            cfg = NS(GemsFarming_ChangeVanguard=change, Campaign_Use2xBook=False, Emotion_Mode='calculate_ignore',
                     Emotion_Fleet1Recover='not_in_dormitory', Emotion_Fleet1Oath=False,
                     Emotion_Fleet1Control='prevent_red_face', Emotion_Fleet1Value=4,
                     Emotion_Fleet1Record=datetime.now(), set_record=Mock(), task_delay=Mock())
            with self.assertRaises(exception):
                GemsEmotion(cfg).check_reduce(7)
            self.assertEqual(cfg.task_delay.call_count, int(change == 'disabled'))
            self.assertEqual(getattr(cfg, 'GEMS_EMOTION_TRIGGERED', False), change == 'ship')

    def test_changing_only_flagship_keeps_vanguard_lower_bound(self):
        obj = object.__new__(GemsFarming)
        obj.config = NS(SERVER='cn', GemsFarming_ChangeVanguard='disabled', StopCondition_RunCount=0,
                        override=Mock(), task_switched=Mock(return_value=True), task_stop=AzurLaneConfig.task_stop)
        obj.campaign = NS(config=NS(Emotion_Fleet1Value=18, set_record=Mock()), ensure_auto_search_exit=Mock())

        def run(*args, **kwargs):
            obj._trigger_lv32 = True

        obj.flagship_change = Mock(return_value=True)
        with patch.object(CampaignRun, 'run', side_effect=run), self.assertRaises(TaskEnd):
            obj.run('16-3')
        obj.campaign.config.set_record.assert_called_once_with(Emotion_Fleet1Value=18)


if __name__ == '__main__':
    unittest.main()
