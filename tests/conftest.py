import os

# Pin the configurable human name so tests never depend on a machine's data/settings.json.
os.environ["CHATROOM_HUMAN_NAME"] = "Human"
