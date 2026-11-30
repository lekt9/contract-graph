import os

# A test must never reach the person: no notify command unless a test sets one.
os.environ["CONTRACT_NOTIFY_COMMAND"] = ""
