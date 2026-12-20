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
