from __future__ import annotations
from helpers import *
from stockdata.scheduler import run_scheduled_update
class TestDeepCheckTest(unittest.TestCase):
    def test_scheduler_next_day(self):
        from datetime import datetime
        wait = seconds_until(8, 0, now=datetime(2026, 6, 3, 8, 0, 1))
        self.assertGreater(wait, 23 * 60 * 60)
    def test_schedule_uses_market_coordinators(self):
        with patch("stockdata.scheduler.AShareCoordinator") as coordinator, patch(
            "stockdata.scheduler.UsUpdateCoordinator"
        ) as us_coordinator:
            run_scheduled_update(db_path="test.sqlite")
        coordinator.assert_called_once_with(db_path="test.sqlite")
        coordinator.return_value.run_once.assert_called_once_with()
        us_coordinator.assert_called_once_with(db_path="test.sqlite", batch_size=200)
        us_coordinator.return_value.run_until_idle.assert_called_once_with()
if __name__ == "__main__":
    unittest.main()
