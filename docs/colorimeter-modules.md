# Colorimeter modules

A module is one Python file with one class. Put it in `~/EasyDAS/colorimeters` and it appears in the
driver list, under its `id`.

```python
from easydas.colorimeters import Colorimeter, ColorimeterError, Reading, register

@register
class MyMeter(Colorimeter):
    id = "mymeter"
    label = "My Meter 3000"

    @classmethod
    def detect(cls):              # optional: descriptions of connected instruments
        return []

    def open(self):               # optional: connect, calibrate
        self.prompt("Put the cap on the instrument")   # returns when the user has done it
        port = self.options.get("port", "COM5")        # from --option port=COM5

    def measure(self):            # required
        return Reading(X, Y, Z)   # absolute CIE 1931 XYZ, Y in cd/m2
        # or Reading.from_xyY(0.283, 0.298, 112)

    def close(self):              # optional
        ...
```

- `measure()` reads what is on screen at that moment and returns when the reading is final. A CRT
  flickers, so integrate over whole refresh cycles.
- Raise `ColorimeterError` with a readable message when a reading fails.
- A module that fails to load is reported by `easydas info` and does not affect the others.
- An installed package can register itself with an entry point in the group `easydas.colorimeters`.

Check a module with `python -m easydas measure --colorimeter mymeter -n 5`.
