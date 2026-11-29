import time
import RPi.GPIO as GPIO

# ==================================================
# KEYPAD CONFIGURATION
# ==================================================

ROWS = [17, 27, 22, 10]
COLS = [25, 24, 23, 18]

KEYS = [
    ["D", "C", "B", "A"],
    ["#", "9", "6", "3"],
    ["0", "8", "5", "2"],
    ["*", "7", "4", "1"],
]


class AlarmKeypad:
    def __init__(self, lcd):
        self.lcd = lcd
        self.failed_attempts = 0

        try:
            with open("password.txt", "r") as file:
                self.password = file.read().strip()
        except FileNotFoundError:
            self.password = "1234"
            with open("password.txt", "w") as file:
                file.write(self.password)

        GPIO.setwarnings(False)
        GPIO.setmode(GPIO.BCM)

        for row in ROWS:
            GPIO.setup(row, GPIO.OUT)
            GPIO.output(row, GPIO.HIGH)

        for col in COLS:
            GPIO.setup(
                col,
                GPIO.IN,
                pull_up_down=GPIO.PUD_UP,
            )

    def notify_owner(self, message):
        print("\nOWNER NOTIFIED:")
        print(message)

        try:
            from notification_service import sendDiscordMessage

            sendDiscordMessage(message)
        except Exception as error:
            print(f"[DISCORD ERROR] {error}")

    def get_key_nowait(self):
        """Return a pressed key, or None if no key is currently pressed."""
        for row_index, row_pin in enumerate(ROWS):
            GPIO.output(row_pin, GPIO.LOW)

            for col_index, col_pin in enumerate(COLS):
                if GPIO.input(col_pin) == GPIO.LOW:
                    key = KEYS[row_index][col_index]

                    # Wait for release so one press is read only once.
                    while GPIO.input(col_pin) == GPIO.LOW:
                        time.sleep(0.01)

                    GPIO.output(row_pin, GPIO.HIGH)
                    return key

            GPIO.output(row_pin, GPIO.HIGH)

        return None

    def get_key(self):
        while True:
            key = self.get_key_nowait()
            if key is not None:
                return key
            time.sleep(0.01)

    def get_code(self, line1="Enter Code:", line2=""):
        code = ""
        self.lcd.display(line1, line2)

        while True:
            key = self.get_key()

            if key.isdigit():
                code += key
                self.lcd.display(line1, "*" * len(code))

            elif key == "*":
                code = ""
                self.lcd.display("Code Cleared", "")
                time.sleep(0.5)
                self.lcd.display(line1, "")

            elif key == "#":
                return code

    def security_menu(self):
        self.lcd.display(
            "A=Away B=Stay",
            "C=PIN D=Disarm",
        )

        while True:
            key = self.get_key()

            if key == "A":
                return "ARMED_AWAY"
            if key == "B":
                return "ARMED_STAY"
            if key == "C":
                return "CHANGE_PIN"
            if key == "D":
                return "DISARMED"

    def change_password(self):
        attempts = 0

        while attempts < 3:
            old_pin = self.get_code("Current PIN", "")

            if old_pin == self.password:
                break

            attempts += 1
            self.notify_owner(
                f"Incorrect PIN for password change. Attempt {attempts}"
            )
            self.lcd.display("Incorrect", f"Attempt {attempts}")
            time.sleep(1)

        if attempts >= 3:
            self.notify_owner("LOCKDOWN: PIN change failed 3 times")
            return "LOCKDOWN"

        new_pin = self.get_code("Enter New PIN", "")
        confirm_pin = self.get_code("Confirm New PIN", "")

        if not new_pin:
            self.lcd.display("PIN Cannot", "Be Empty")
            time.sleep(1)
            return False

        if new_pin != confirm_pin:
            self.lcd.display("PIN Mismatch", "Try Again")
            time.sleep(1)
            return False

        self.password = new_pin
        with open("password.txt", "w") as file:
            file.write(new_pin)

        self.lcd.display("PIN Updated", "Successfully")
        time.sleep(1)
        return True

    def disarm(self):
        attempts = 0

        while True:
            code = self.get_code()

            if code == self.password:
                return "DISARMED"

            attempts += 1
            self.notify_owner(
                f"Wrong PIN entered. Attempt {attempts}"
            )

            if attempts >= 3:
                self.notify_owner("LOCKDOWN MODE ACTIVATED")
                return "LOCKDOWN"

            self.lcd.display("Wrong Code", f"Attempt {attempts}")
            time.sleep(1)

    def authenticate(self):
        while self.failed_attempts < 3:
            code = self.get_code()

            if code == self.password:
                self.failed_attempts = 0
                return self.security_menu()

            self.failed_attempts += 1
            attempt = self.failed_attempts

            self.notify_owner(f"Wrong PIN entered. Attempt {attempt}.")
            if attempt == 3:
                self.lcd.display("Wrong Code x3", "Owner Alerted")
                return "LOCKDOWN"

            message = "LAST ATTEMPT" if attempt == 2 else "Try Again"
            self.lcd.display("Wrong Code", message)
            time.sleep(1)

        return "LOCKDOWN"
