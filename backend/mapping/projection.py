"""Web Mercator tile coordinates for the offline raster provider."""
import math

TILE_SIZE = 256


def latlon_to_tile(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Convert geographic coordinates to fractional Web Mercator tile units."""
    lat_rad = math.radians(math.copysign(min(abs(lat), 85.05112878), lat))
    n = 2.0 ** zoom
    xtile = (lon + 180.0) / 360.0 * n
    ytile = (1.0 - math.log(math.tan(lat_rad) + (1.0 / math.cos(lat_rad))) / math.pi) / 2.0 * n
    return xtile, ytile

