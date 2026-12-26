# Requests from the apps side to the core

- **Keep `qemu.add_forward()` and `qemu.remove_forward()`** as they are.
  `remote.py` uses them for UDP ports that live as long as one viewer and must not
  be saved in the machine's settings.
