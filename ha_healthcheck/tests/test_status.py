import unittest

from healthcheck import status


class StatusTest(unittest.TestCase):
    def test_sensors(self):
        sent = []
        post = lambda path, body: sent.append((path, body))  # noqa: E731
        status.publish_agent({"status": "awaiting_approval", "plan": {"summary": "s", "steps": [{"status": "pending"}, {"status": "done"}],
                                                                       "needs_human": ["a"]}}, post=post)
        status.publish_agent(None, post=post)
        status.publish_score(45, 26, post=post)
        self.assertEqual(sent[0][0], "/api/states/sensor.caretaker_status")
        self.assertEqual(sent[0][1]["state"], "waiting_for_you")
        self.assertEqual(sent[0][1]["attributes"]["pending_steps"], 1)
        self.assertEqual(sent[1][1]["state"], "idle")
        self.assertEqual(sent[2][1]["state"], 45)

    def test_failure_is_swallowed(self):
        def boom(*a):
            raise RuntimeError("HA down")
        status.publish_score(1, post=boom)   # must not raise


if __name__ == "__main__":
    unittest.main()


class WeeklyTest(unittest.TestCase):
    def test_weekly_plan_notifies_and_busy_is_quiet(self):
        from unittest import mock
        from healthcheck import agent, caretaker, collect
        sent = []
        with mock.patch.object(agent, "investigate", return_value={"plan": {"summary": "Two dead sensors.", "steps": [{"status": "pending"}]}}), \
             mock.patch.object(collect, "rest_post", side_effect=lambda p, b: sent.append(b)):
            caretaker._weekly_agent("ct_x")
        self.assertIn("1 step ready", sent[0]["message"])
        with mock.patch.object(agent, "investigate", side_effect=RuntimeError("a plan is waiting for the owner")), \
             mock.patch.object(collect, "rest_post", side_effect=lambda p, b: sent.append(b)):
            caretaker._weekly_agent("ct_x")
        self.assertEqual(len(sent), 1)
