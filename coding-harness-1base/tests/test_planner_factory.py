import pytest

from app.core.exceptions import ValidationError
from app.planners.factory import PlannerFactory
from app.planners.llm import LLMPlanner
from app.planners.simple import SimplePlanner


def test_planner_factory_creates_simple_planner():
    planner = PlannerFactory.create("simple")
    assert isinstance(planner, SimplePlanner)


def test_planner_factory_creates_openai_planner(monkeypatch):
    monkeypatch.setattr("app.planners.factory.settings.llm_provider", "openai")
    monkeypatch.setattr("app.planners.factory.settings.openai_api_key", "test-key")
    planner = PlannerFactory.create("openai")
    assert isinstance(planner, LLMPlanner)


def test_planner_factory_requires_api_key_for_openai(monkeypatch):
    monkeypatch.setattr("app.planners.factory.settings.openai_api_key", None)
    with pytest.raises(ValidationError, match="OPENAI_API_KEY"):
        PlannerFactory.create("openai")


def test_planner_factory_rejects_unknown_planner():
    with pytest.raises(ValidationError):
        PlannerFactory.create("unknown")
