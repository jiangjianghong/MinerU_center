# tests/test_config_schedule_strategy.py
from app.models.config import CenterConfig, ConfigUpdate, ScheduleStrategy


def test_default_strategy_is_least_loaded():
    assert CenterConfig().schedule_strategy == ScheduleStrategy.LEAST_LOADED.value


def test_config_accepts_strategy_override():
    cfg = CenterConfig(schedule_strategy="round_robin")
    assert cfg.schedule_strategy == "round_robin"


def test_config_update_has_optional_strategy():
    assert ConfigUpdate().schedule_strategy is None
    assert ConfigUpdate(schedule_strategy="fill_first").schedule_strategy == "fill_first"
