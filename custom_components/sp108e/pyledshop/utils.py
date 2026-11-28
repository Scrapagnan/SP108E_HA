def clamp(value, min=0, max=255):
  """
  Clamps a value to be within the specified range

  Since led shop uses bytes for most data, the defaults are 0-255
  """
  if value > max:
    return max
  elif value < min:
    return min
  else:
    return value


PREVIEW_FRAME_SIZE = 900  # 300 RGB pixels, the most CMD_CUSTOM_PREVIEW takes


def preview_frame(pixels, leds_per_segment):
  """
  Lays out [r, g, b] pixels in the 900-byte CMD_CUSTOM_PREVIEW frame

  The controller spreads the frame over the configured LEDs per segment:
  pixel n sits at byte stride * n with stride = (300 // leds_per_segment) * 3.
  Unused bytes stay 0 (LED off). ValueError if the pixels don't fit.
  """
  stride = (PREVIEW_FRAME_SIZE // 3 // leds_per_segment) * 3
  if stride == 0 or len(pixels) * stride > PREVIEW_FRAME_SIZE:
    raise ValueError(
      f"{len(pixels)} pixels don't fit the preview with {leds_per_segment} LEDs per segment"
    )
  frame = bytearray(PREVIEW_FRAME_SIZE)
  for n, rgb in enumerate(pixels):
    if len(rgb) != 3:
      raise ValueError(f"Pixel {n} is {rgb!r}, expected [r, g, b]")
    frame[stride * n:stride * n + 3] = bytes(clamp(int(c)) for c in rgb)
  return bytes(frame)
