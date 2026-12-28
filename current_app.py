"""The app this copy of the agent watches, loaded once from app.json.

Each copy of the agent has its own app.json. Modules import APP from here.
A broken file stops the program at start-up, with a message naming the
setting, before anything touches the network or the cluster.
"""

from pathlib import Path

from app_config import load_app_config

CONFIG_PATH = Path(__file__).resolve().parent / "app.json"
APP = load_app_config(CONFIG_PATH)
