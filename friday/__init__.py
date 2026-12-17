"""FRIDAY - Local AI Assistant Orchestrator

Core package for the redesigned FRIDAY architecture.
"""
from .config import Config
from .orchestrator import FRIDAYOrchestrator

__version__ = "0.1.0"
__author__ = "Amber"

# Lazy import of cli to avoid circular imports
def _get_main():
    from .cli import main
    return main