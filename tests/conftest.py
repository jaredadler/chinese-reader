import os
import tempfile

# Set before app.main is imported, so tests never touch ./data or Google Cloud
os.environ["STORAGE"] = "local"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="zhuyin-test-")
os.environ["FAKE_AI"] = "1"
os.environ["MOEDICT"] = "off"
