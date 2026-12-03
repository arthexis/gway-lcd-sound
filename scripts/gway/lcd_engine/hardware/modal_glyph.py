"""CGRAM slot reserved for the reverse-video modal marker."""

MODAL_SLOT = 5  # Voice progress uses slots 0 through 4.
# Two dark chevrons on a lit 5x8 background.
MODAL_GLYPH = (31, 11, 21, 26, 21, 11, 31, 31)


def write_modal_frame(lcd, line1, line2):
    if not lcd.modal_glyph_ready:
        lcd.command(0x40 + MODAL_SLOT * 8)
        for row in MODAL_GLYPH:
            lcd.data(row)
        lcd.modal_glyph_ready = True
    lcd.write_frame(chr(MODAL_SLOT) + line1[1:], line2)
