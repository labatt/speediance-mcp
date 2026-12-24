import copy
import unittest
from unittest.mock import Mock
from mcp.server.mcpserver.exceptions import ToolError
from speediance_mcp.tools.rests import update_workout_rests
from tests.fixtures import TEMPLATE_9001


class RestTests(unittest.TestCase):
    def setUp(self):
        self.app = Mock()
        self.app.memory.fact_digest.return_value = {"constraints": {"hard": []}, "legacyUnreviewed": []}
        self.detail = copy.deepcopy(TEMPLATE_9001)
        self.detail.update(totalCapacity=2500, deviceType=1)
        first = self.detail["actionLibraryList"][0]
        first.update(sportMode="2,3", selectCompletionMethod="1,1", breakTime="60,60", rmPercent=65)
        self.detail["actionLibraryList"] = [dict(first, sort=3), first, dict(first, sort=2, templatePresetId=1)]
        self.api = self.app.api
        self.api.templates.return_value = [dict(self.detail, actionNum=3)]
        self.api.template.return_value = self.detail
        self.api.save_template.side_effect = self.save

    def save(self, body):
        self.api.template.return_value = dict(copy.deepcopy(body), id=9002)

    def edit(self, seconds=120, preview=False):
        return update_workout_rests(self.app, self.detail["code"], seconds, preview)

    def test_preview(self):
        self.assertEqual(len(self.edit(preview=True)["changes"]), 2)
        self.api.save_template.assert_not_called()

    def test_only_transitions_change(self):
        expected = copy.deepcopy(self.detail)
        for action in expected["actionLibraryList"][1:]:
            action.update(breakTime="60,120", breakTime2="60,120")
        self.assertTrue(self.edit()["verified"])
        self.api.save_template.assert_called_once_with(expected)
        self.assertEqual(self.detail["actionLibraryList"][1]["breakTime"], "60,60")

    def test_noop(self):
        self.assertTrue(self.edit(60)["verified"])
        self.api.save_template.assert_not_called()

    def test_invalid(self):
        for value in (True, 7.5, -1, 601):
            with self.assertRaises(ToolError):
                self.edit(value)
        self.detail["actionLibraryList"][1]["breakTime2"] = "60"
        with self.assertRaises(ToolError):
            self.edit()
        self.api.save_template.assert_not_called()

    def test_concurrent_edit(self):
        self.api.templates.side_effect = [[self.detail], [dict(self.detail, id=9002)]]
        with self.assertRaises(ToolError):
            self.edit()
        self.api.save_template.assert_not_called()

    def test_detect_server_reset(self):
        def reset(body):
            self.save(body)
            self.api.template.return_value["actionLibraryList"][1]["sportMode"] = "1,1"
        self.api.save_template.side_effect = reset
        result = self.edit()
        self.assertFalse(result["verified"])
        self.assertIn("Exercise 1: sportMode", result["mismatches"])

    def test_kg_legacy_no_write(self):
        self.api.unit = "kg"
        with self.assertRaises(ToolError):
            self.edit()
        self.api.save_template.assert_not_called()

    def test_legacy_kg_round_trip(self):
        self.api.unit = "kg"
        self.detail["totalCapacity"] = 210
        for action in self.detail["actionLibraryList"]:
            action.update(templatePresetId=-1, weights="10,15", totalWeights="10,15", capacity=70)

        def save_legacy(payload):
            # The legacy endpoint divides supplied loads by 2.2 on kg accounts.
            self.assertEqual(payload["totalCapacity"], 462)
            saved = copy.deepcopy(payload)
            for action in saved["actionLibraryList"]:
                self.assertEqual(action["capacity"], 154)
                for field in ("weights", "totalWeights"):
                    self.assertEqual(action[field], "22.0,33.0")
                    action[field] = "10.00,15.00"
            self.api.template.return_value = saved

        self.api.save_template.side_effect = save_legacy
        self.assertTrue(self.edit()["verified"])
        self.api.save_template.assert_called_once()

    def test_refuse_inconsistent_legacy_weights(self):
        self.api.unit = "kg"
        for action in self.detail["actionLibraryList"]:
            action.update(templatePresetId=-1, totalWeights="30,41", capacity=70)
        with self.assertRaises(ToolError):
            self.edit()
        self.api.save_template.assert_not_called()

    def test_regular_kg_stays_unscaled(self):
        self.api.unit = "kg"
        for action in self.detail["actionLibraryList"]:
            action.update(templatePresetId=1)
        self.assertTrue(self.edit()["verified"])
        sent = self.api.save_template.call_args.args[0]
        self.assertEqual(sent["totalCapacity"], 2500)
        self.assertEqual(sent["actionLibraryList"][0]["weights"], "30.0,40.0")

    def test_unexpected_weight_change_is_reported(self):
        def reset(body):
            self.save(body)
            self.api.template.return_value["actionLibraryList"][0]["weights"] = "13,18"
        self.api.save_template.side_effect = reset
        result = self.edit()
        self.assertFalse(result["verified"])
        self.assertIn("weights", result["mismatches"][0])
        self.api.save_template.assert_called_once()
