"""flowguard: stop coding agents from carrying private repository data into public places."""

from .guard import FlowGuard
from .learn import Event, Rule, learn
from .model import Action, Decision, Registry, RepoInfo, flows_to

__all__ = ["Action", "Decision", "Event", "FlowGuard", "Registry", "RepoInfo", "Rule", "flows_to", "learn"]
__version__ = "0.2.0"
