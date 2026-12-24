"""Type in readings from an instrument that has no driver."""
from . import Colorimeter, ColorimeterError, Reading, register


@register
class Manual(Colorimeter):
    id = "manual"
    label = "Type readings in by hand"

    def measure(self) -> Reading:
        text = self.prompt("Reading as 'x y Y' (for example 0.283 0.298 112): ")
        try:
            x, y, lum = (float(v) for v in (text or "").replace(",", " ").split())
            if not (x > 0 and y > 0 and x + y < 1 and lum >= 0):
                raise ValueError
        except ValueError:
            raise ColorimeterError(f"Not a valid x y Y reading: {text!r}") from None
        return Reading.from_xyY(x, y, lum)
