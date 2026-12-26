# Requests from the apps side to the core

1. **No microphone by default.** `virtio-sound-pci` also gives the guest a sound
   input, so any program in it can listen to the host's microphone. With
   `streams=1` the card should only play. An option could turn the input on.
2. **Keep `qemu.add_forward()` and `qemu.remove_forward()`** as they are.
   `remote.py` uses them for UDP ports that live as long as one viewer and must not
   be saved in the machine's settings.
