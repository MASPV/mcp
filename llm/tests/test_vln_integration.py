"""Integration tests run with the MCP web interpreter, without a simulator."""
import asyncio
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main_ai as app


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_web_and_mcp_expose_the_same_extension(self):
        tools = {t.name for t in await app.mcp.list_tools()}
        chat = {t["function"]["name"] for t in app.assistant.tools}
        expected = {"start_vln_task", "get_vln_task_status", "cancel_vln_task"}
        self.assertIn("switch_sim_mode", tools)
        self.assertEqual(tools & expected, expected if app.vln.tasks else set())
        self.assertEqual(chat & expected, tools & expected)
        html = app.get_web_interface()
        self.assertNotIn("navAir", html)
        self.assertEqual('aria-label="无人机导航" hidden' in html, app.vln.tasks is None)
        self.assertNotIn("__AIR_DESCRIPTION__", html)

    async def test_one_air_entry_and_standard_fallback(self):
        for mode, ready in (("air", True), ("air", False), ("car", True)):
            with (self.subTest(mode=mode, ready=ready),
                  patch.object(app.vln, "tasks", None),
                  patch.object(app.vln, "camera_profile_available", return_value=ready),
                  patch.object(app.vln, "CARLA_PORT", 3200),
                  patch.object(app.vln, "ports_free", return_value=True),
                  patch.object(app, "carla_client", MagicMock(prepare_restart=AsyncMock())),
                  patch.object(app, "air_client", MagicMock(connect=AsyncMock(return_value="OK"))),
                  patch.object(app, "_current_map_name", return_value="Town03"),
                  patch.object(app.sim_process, "launch_info", return_value=("sim.exe", False, ".")),
                  patch.object(app.sim_process, "stop_owned") as kill,
                  patch.object(app, "_port_open", return_value=False),
                  patch.object(app, "_wait_port", return_value=True),
                  patch.object(app, "ensure_airsim_settings", return_value=("ok", "")) as settings,
                  patch.object(app.carla, "Client", MagicMock()),
                  patch.object(app.subprocess, "CREATE_NEW_PROCESS_GROUP", 0, create=True),
                  patch.object(app.sim_process, "launch") as launch,
                  patch.object(asyncio, "sleep", AsyncMock())):
                result = await app.switch_sim_mode_impl(mode)
                self.assertTrue(result.startswith("✅"), result)
                kill.assert_called_once()
                args = launch.call_args.args[0]
                if mode == "air" and ready:
                    self.assertIn("Town10HD?GAME=AIR", args)
                    self.assertIn("-carla-rpc-port=3200", args)
                    self.assertEqual(args[args.index("--settings")+1], str(app.vln.CAMERA))
                    settings.assert_not_called()
                else:
                    self.assertIn("Town03?GAME=" + ("CARLA" if mode == "car" else "AIR"), args)
                    self.assertIn("-carla-rpc-port=2000", args)
                    self.assertNotIn("--settings", args)

    async def test_external_simulator_is_left_connected(self):
        with (patch.object(app.vln, "tasks", None),
              patch.object(app.sim_process, "launch_info", return_value=("sim.exe", False, ".")),
              patch.object(app, "_current_map_name", return_value="Town10HD"),
              patch.object(app, "_port_open", return_value=True),
              patch.object(app.sim_process, "check_owned", return_value=False),
              patch.object(app.carla_client, "prepare_restart", AsyncMock()) as release,
              patch.object(app.sim_process, "stop_owned") as stop):
            result = await app.switch_sim_mode_impl("car")
            self.assertIn("外部仿真器", result)
            release.assert_not_awaited()
            stop.assert_not_called()

    @unittest.skipUnless(app.vln.tasks, "VLN extension disabled")
    async def test_active_navigation_blocks_restarts_and_flight(self):
        from vln.Main import runlog
        with (TemporaryDirectory() as root, patch.object(runlog, "RUNS", Path(root)),
              patch.object(runlog, "CONTROL_DIR", Path(root)),
              patch.object(app.sim_process, "stop_owned") as kill,
              patch.object(app.air_client, "_run", side_effect=AssertionError)):
            runlog.save_json(Path(root) / ".current.json",
                             runlog.worker_record(runlog.new_run_id(), os.getpid()))
            reply = await app.run_tool("switch_sim_mode", '{"mode":"air"}')
            self.assertFalse(reply["success"])
            self.assertIn("VLN", reply["message"])
            kill.assert_not_called()
            self.assertFalse(await app.carla_client._ensure_map("Town03"))
            self.assertFalse(await app.carla_client.load_world("Town03"))
            self.assertIn("VLN", await app.air_client.land())
            self.assertIn("VLN", await app.cleanup_scene_impl())
            self.assertIn("没有", await app.air_client.stop_cruise())
