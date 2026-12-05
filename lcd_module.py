from RPLCD.i2c import CharLCD

class LCD:

    def __init__(self):

        self.lcd = CharLCD(
            i2c_expander='PCF8574',
            address=0x27,
            port=1,
            cols=16,
            rows=2
        )

    def display(self, line1="", line2=""):

        self.lcd.clear()

        self.lcd.cursor_pos = (0, 0)
        self.lcd.write_string(str(line1)[:16])

        self.lcd.cursor_pos = (1, 0)
        self.lcd.write_string(str(line2)[:16])
