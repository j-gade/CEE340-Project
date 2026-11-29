import time
from datetime import datetime

import RPi.GPIO as GPIO
import adafruit_dht
import board

from lcd_module import LCD
from keypad_module import AlarmKeypad
from notification_service import sendDiscordMessage


# ==================================================
# GPIO PINS AND SETTINGS
# ==================================================

PIR_PIN = 26
ACTIVE_BUZZER_PIN = 12
PASSIVE_BUZZER_PIN = 16

TEMP_THRESHOLD = 28.0
TEMP_RISE_THRESHOLD = 5.0

EXIT_DELAY = 10
ENTRY_DELAY = 10


# ==================================================
# GPIO SETUP
# ==================================================

GPIO.setwarnings(False)
GPIO.setmode(GPIO.BCM)

GPIO.setup(PIR_PIN, GPIO.IN)

GPIO.setup(ACTIVE_BUZZER_PIN, GPIO.OUT)
GPIO.output(ACTIVE_BUZZER_PIN, GPIO.LOW)

GPIO.setup(PASSIVE_BUZZER_PIN, GPIO.OUT)
speaker = GPIO.PWM(PASSIVE_BUZZER_PIN, 1000)


# ==================================================
# LOGGING AND NOTIFICATIONS
# ==================================================

def log_event(message):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {message}"
    print(line)

    with open("alarm_log.txt", "a") as file:
        file.write(line + "\n")


def notify(message):
    try:
        sendDiscordMessage(message)
    except Exception as error:
        print(f"[DISCORD ERROR] {error}")


# ==================================================
# SENSORS
# ==================================================

class DHT11Sensor:
    def __init__(self, threshold=TEMP_THRESHOLD):
        self.sensor = adafruit_dht.DHT11(board.D4)
        self.current_temp = None
        self.previous_temp = None
        self.humidity = 0.0
        self.threshold = threshold

    def read_temperature(self):
        try:
            temperature = self.sensor.temperature
            humidity = self.sensor.humidity

            if temperature is not None:
                if self.current_temp is not None:
                    self.previous_temp = self.current_temp
                self.current_temp = float(temperature)

            if humidity is not None:
                self.humidity = float(humidity)

        except Exception:
            # DHT sensors can occasionally fail to return a reading.
            pass

        return self.current_temp

    def high_temp(self):
        return (
            self.current_temp is not None
            and self.current_temp > self.threshold
        )

    def sudden_rise(self):
        return (
            self.current_temp is not None
            and self.previous_temp is not None
            and self.current_temp - self.previous_temp >= TEMP_RISE_THRESHOLD
        )


class MotionSensor:
    def __init__(self, pin):
        self.pin = pin

    def detected(self):
        return GPIO.input(self.pin) == GPIO.HIGH


# ==================================================
# BUZZERS AND LOCKDOWN
# ==================================================

def short_beep():
    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.HIGH)
    time.sleep(0.1)
    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.LOW)


def enter_lockdown(lcd):
    log_event("LOCKDOWN MODE")
    notify("🚨 LOCKDOWN MODE: 3 INCORRECT PIN ATTEMPTS")

    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.HIGH)
    speaker.start(50)

    while True:
        lcd.display("LOCKDOWN", "OWNER ALERTED")
        time.sleep(1)


# ==================================================
# MENU AND ARMING
# ==================================================

def resolve_menu_choice(keypad, choice):
    """Handle PIN changes and return the next actual system mode."""
    while choice == "CHANGE_PIN":
        result = keypad.change_password()

        if result == "LOCKDOWN":
            return "LOCKDOWN"

        choice = keypad.security_menu()

    return choice


def arm_countdown(keypad, starting_mode):
    """
    Run the exit delay while checking the keypad.

    Enter a valid PIN and press # to cancel the countdown and open
    the security menu. Selecting Away or Stay starts a new countdown.
    """
    mode = starting_mode
    remaining = EXIT_DELAY
    entered_pin = ""
    wrong_attempts = 0
    next_tick = time.monotonic()

    keypad.lcd.display(
        "Arming...",
        f"PIN: {remaining}s",
    )

    while remaining > 0:
        key = keypad.get_key_nowait()

        if key is not None:
            if key.isdigit():
                entered_pin += key
                keypad.lcd.display("Enter PIN then #", "*" * len(entered_pin))

            elif key == "*":
                entered_pin = ""
                keypad.lcd.display("PIN Cleared", "")
                time.sleep(0.4)

            elif key == "#":
                if entered_pin == keypad.password:
                    entered_pin = ""
                    wrong_attempts = 0
                    log_event("Arming cancelled by valid PIN")

                    mode = resolve_menu_choice(
                        keypad,
                        keypad.security_menu(),
                    )

                    if mode in ("DISARMED", "LOCKDOWN"):
                        return mode

                    # Away or Stay was selected: restart the full delay.
                    remaining = EXIT_DELAY
                    next_tick = time.monotonic()
                    continue

                wrong_attempts += 1
                entered_pin = ""
                keypad.lcd.display(
                    "Wrong PIN",
                    f"Attempt {wrong_attempts}",
                )
                time.sleep(0.8)

                if wrong_attempts >= 3:
                    return "LOCKDOWN"

                keypad.lcd.display("Arming...", f"PIN: {remaining}s")

        now = time.monotonic()
        if now >= next_tick:
            short_beep()
            remaining -= 1

            if remaining > 0:
                keypad.lcd.display(
                    f"Arming {mode[-4:]}",
                    f"PIN: {remaining}s",
                )

            next_tick = now + 1

        time.sleep(0.02)

    return mode


# ==================================================
# ALARM RESPONSE
# ==================================================

def wait_for_disarm(keypad, lcd):
    log_event("ALARM ACTIVATED")
    notify("🚨 ALARM ACTIVATED 🚨")

    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.HIGH)
    speaker.start(50)
    lcd.display("ALARM ACTIVE", "Enter PIN")

    result = keypad.disarm()

    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.LOW)
    speaker.stop()

    if result == "DISARMED":
        lcd.display("System", "Disarmed")
        log_event("System Disarmed")
        notify("✅ System Disarmed")
        time.sleep(1)

    return result


# ==================================================
# MAIN LOOP
# ==================================================

def run_alarm_system():
    lcd = LCD()
    keypad = AlarmKeypad(lcd)
    motion_sensor = MotionSensor(PIR_PIN)
    temp_sensor = DHT11Sensor(TEMP_THRESHOLD)

    print("Keypad initialized")

    mode = keypad.authenticate()

    while True:
        mode = resolve_menu_choice(keypad, mode)

        if mode == "LOCKDOWN":
            enter_lockdown(lcd)

        if mode == "DISARMED":
            lcd.display("System", "Disarmed")
            mode = keypad.security_menu()
            continue

        # Both Away and Stay use the exit delay. The keypad is checked
        # throughout it so a valid PIN can interrupt the countdown.
        mode = arm_countdown(keypad, mode)

        if mode == "LOCKDOWN":
            enter_lockdown(lcd)

        if mode == "DISARMED":
            continue

        lcd.display("System Armed", mode)
        log_event(f"System Armed: {mode}")
        notify(f"Alarm Armed: {mode}")

        # Monitor sensors until one triggers.
        while True:
            temperature = temp_sensor.read_temperature()
            humidity = temp_sensor.humidity

            lcd.display(
                f"{temperature:.1f}C" if temperature is not None else "Temp: --",
                f"H:{humidity:.0f}%",
            )

            trigger_type = None

            # PIR remains active in both Away and Stay modes.
            if motion_sensor.detected():
                trigger_type = "MOTION"
            elif temp_sensor.high_temp():
                trigger_type = "HIGH_TEMP"
            elif temp_sensor.sudden_rise():
                trigger_type = "TEMP_RISE"

            if trigger_type is not None:
                break

            time.sleep(0.2)

        log_event(f"{trigger_type} Detected")
        log_event("Intrusion Detected")
        notify(f"🚨 Intrusion Detected: {trigger_type}")

        if trigger_type == "MOTION":
            lcd.display("MOTION", "Entry Delay")
        elif trigger_type == "HIGH_TEMP":
            lcd.display("HIGH TEMP", "Entry Delay")
        else:
            lcd.display("TEMP RISE", "Entry Delay")

        # Entry delay before the audible alarm begins.
        for remaining in range(ENTRY_DELAY, 0, -1):
            lcd.display("Entry Delay", f"{remaining}s")
            short_beep()
            time.sleep(1)

        result = wait_for_disarm(keypad, lcd)

        if result == "LOCKDOWN":
            enter_lockdown(lcd)

        # After a successful disarm, let the user choose the next mode.
        mode = keypad.security_menu()


# ==================================================
# PROGRAM START
# ==================================================

try:
    log_event("System Started")
    notify("Home Alarm System Started")
    run_alarm_system()

except KeyboardInterrupt:
    print("\nProgram stopped")

finally:
    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.LOW)

    try:
        speaker.stop()
    except Exception:
        pass

    GPIO.cleanup()
    print("GPIO Cleaned Up")
