# Changelog

## 0.5.2

- Privacy: household names (from your Home Assistant people) are replaced with `<person>` in everything sent, including entity IDs like `light.dylan_s_lamp`. Before this, names inside entity and device names could be sent.

## 0.5.1

- Fix: the add-on page's buttons and the Caretaker section did nothing (a quote in the Caretaker text broke the page's script). Added a test that checks the page's script parses.

## 0.5.0
- **Release alerts (free, on by default).** When a new Home Assistant release is out, one notification
  lists which of its breaking changes affect your setup and what to do, before you update. Matched on
  this device; only the public release notes are downloaded. Dismissed once you've updated. Turn it off
  with the **Release alerts** option.
- Option names and descriptions in the Configuration tab.
