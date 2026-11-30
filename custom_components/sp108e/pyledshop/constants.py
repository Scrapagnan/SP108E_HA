from enum import IntEnum

class CommandFlag(IntEnum):
  """
  All messages to the device must be wrapped in a start and end flag

  Mostly for internal use, prefer to use the functions on WifiLedShopLight instead.
  """
  START = 0x38
  END = 0x83

class Command(IntEnum):
  """
  Commands that can be sent to the device.

  Mostly for internal use, prefer to use the functions on WifiLedShopLight instead.

  To be used with WifiLedShopLight.send_command()
  """
  TOGGLE = 0xAA
  SET_COLOR = 0x22
  SET_BRIGHTNESS = 0x2A
  SET_WHITE = 0x08
  SET_SPEED = 0x03
  SET_PRESET = 0x2C
  SET_CUSTOM = 0x02
  SET_LIGHTS_PER_SEGMENT = 0x2D
  SET_SEGMENT_COUNT = 0x2E
  SET_IC_TYPE = 0x1C
  SET_COLOR_ORDER = 0x3C
  CUSTOM_PREVIEW = 0x24  # own handshake: WifiLedShopLight.async_show_pixels
  CUSTOM_RECORD = 0x4C  # own handshake: WifiLedShopLight._record_custom
  CUSTOM_DELETE = 0x07  # data: slot 1-12, replies b"1"
  GET_RECORD_NUM = 0x20  # replies one byte: recorded custom effects
  AUTO_MODE = 0x06  # cycles through the preset effects by itself
  SYNC = 0x10
  GET_ID = 0x77

class StatePosition(IntEnum):
  """
  State is returned from the device as a byte array.

  This provides the position of each piece of useful data within the state bytearray.
  """
  IS_ON = 1
  COLOR_R = 10
  COLOR_G = 11
  COLOR_B = 12
  MODE = 2
  SPEED = 3
  BRIGHTNESS = 4
  WHITE = 15
  COLOR_ORDER = 5
  IC_TYPE = 13
  LEDS_PER_SEGMENT = 6  # 2 bytes, big-endian (but written little-endian)
  SEGMENTS = 8  # 2 bytes, big-endian (but written as 1 byte)
  RECORDED_PATTERNS = 14  # custom patterns recorded with the phone app

class MonoEffect(IntEnum):
  """
  Preset effects that are for a single, user customizable color

  To be used with WifiLedShopLight.set_preset()
  """
  SOLID = 211
  BREATHING = 206
  METEOR = 205
  FLOW = 208
  WAVE = 209
  FLASH = 210
  STACK = 207
  CATCHUP = 212

class CustomEffect(IntEnum):
  """
  Sets the brightness of the light (0 to 255)

  To be used with WifiLedShopLight.set_custom()
  """
  CUSTOM_1 = 1
  CUSTOM_2 = 2
  CUSTOM_3 = 3
  CUSTOM_4 = 4
  CUSTOM_5 = 5
  CUSTOM_6 = 6
  CUSTOM_7 = 7
  CUSTOM_8 = 8
  CUSTOM_9 = 9
  CUSTOM_10 = 10
  CUSTOM_11 = 11
  CUSTOM_12 = 12

# Values for Command.SET_IC_TYPE / StatePosition.IC_TYPE
IC_TYPES = {
  'SM16703': 0x00, 'TM1804': 0x01, 'UCS1903': 0x02, 'WS2811': 0x03,
  # Same protocol as WS2811: the controller stores (and reports) them all as 0x03
  'WS2812B': 0x03, 'WS2813': 0x03, 'WS2815': 0x03,
  'WS2801': 0x04, 'SK6812': 0x05, 'LPD6803': 0x06, 'LPD8806': 0x07,
  'APA102': 0x08, 'APA105': 0x09, 'DMX512': 0x0A, 'TM1914': 0x0B,
  'TM1913': 0x0C, 'P9813': 0x0D, 'INK1003': 0x0E, 'P943S': 0x0F,
  'P9411': 0x10, 'P9413': 0x11, 'TX1812': 0x12, 'TX1813': 0x13,
  'GS8206': 0x14, 'GS8208': 0x15, 'SK9822': 0x16, 'TM1814': 0x17,
  'SK6812_RGBW': 0x18, 'P9414': 0x19, 'P9412': 0x1A,
}

# Chips with a white channel: the light gets an RGBW color mode (white = Command.SET_WHITE)
RGBW_IC_TYPES = {IC_TYPES['TM1814'], IC_TYPES['SK6812_RGBW']}

# Values for Command.SET_COLOR_ORDER / StatePosition.COLOR_ORDER
COLOR_ORDERS = {'RGB': 0x00, 'RBG': 0x01, 'GRB': 0x02, 'GBR': 0x03, 'BRG': 0x04, 'BGR': 0x05}

# Limits for SET_LIGHTS_PER_SEGMENT / SET_SEGMENT_COUNT
MAX_TOTAL_LEDS = 2048  # LEDs/segment x segments, checked by the controller (tested)
MAX_LEDS_PER_SEGMENT = MAX_TOTAL_LEDS
MAX_SEGMENTS = 255  # single byte
