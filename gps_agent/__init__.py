"""Local GPS agent: rule-based skills run on one snapshot every 10 s (see gps_agent/core.py)."""
from gps_agent.core import (ARRIVED, LIVE_ETA, Event, Skill, answer, event_store, is_arrived,  # noqa: F401
                            live_eta, load_skills, register, run_tick, tick)
