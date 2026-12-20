# Agent UI click-through

Runs the real add-on web UI against the fake HA (`tests/fake_ha.py`) with a scripted model, then
clicks through it in headless Chrome: start an investigation, check the plan (real names shown locally,
"Needs you", diffs), approve, wait for all steps to pass, undo one, and chat.

```bash
pip install playwright   # uses /usr/bin/google-chrome
python3 serve_demo.py &  # serves on :8765
python3 ui_test.py       # writes plan.png, done.png, chat.png
```
