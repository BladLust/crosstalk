import os

# Pin local machine settings so tests never depend on data/settings.json.
os.environ["CHATROOM_HUMAN_NAME"] = "Human"
os.environ["CHATROOM_DEFAULT_ROOM"] = "General"
