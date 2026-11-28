from .constants import StatePosition, MonoEffect

class WifiLedShopLightState:
  def __init__(self):
    self.is_on = False
    self.color = (255, 255, 255)
    self.brightness = 255
    self.white = 255
    self.mode = MonoEffect.SOLID
    self.speed = 255
    self.ic_type = None
    self.color_order = None
    self.leds_per_segment = None
    self.segments = None
    self.recorded_patterns = None

  def __repr__(self):
    return f"""
      is_on: {self.is_on}
      color: {self.color}
      brightness: {self.brightness}
      mode: {self.mode}
      speed: {self.speed}
    """

  def update_from_sync(self, sync_data):
    self.is_on = bool(sync_data[StatePosition.IS_ON])
    self.color = (
      sync_data[StatePosition.COLOR_R],
      sync_data[StatePosition.COLOR_G],
      sync_data[StatePosition.COLOR_B],
    )
    self.mode = sync_data[StatePosition.MODE]
    self.speed = sync_data[StatePosition.SPEED]
    self.brightness = sync_data[StatePosition.BRIGHTNESS]
    self.white = sync_data[StatePosition.WHITE]
    self.color_order = sync_data[StatePosition.COLOR_ORDER]
    self.ic_type = sync_data[StatePosition.IC_TYPE]
    p = StatePosition.LEDS_PER_SEGMENT
    self.leds_per_segment = int.from_bytes(sync_data[p:p + 2], 'big')
    p = StatePosition.SEGMENTS
    self.segments = int.from_bytes(sync_data[p:p + 2], 'big')
    self.recorded_patterns = sync_data[StatePosition.RECORDED_PATTERNS]
