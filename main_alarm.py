import time
from datetime import datetime

import RPi.GPIO as GPIO
import adafruit_dht
import board

from lcd_module import LCD
from keypad_module1 import AlarmKeypad
from notification_service import sendDiscordMessage, sendTextMessage


# ==================================================
# SETTINGS
# ==================================================

# GPIO.BCM pin numbering
PIR_PIN = 26
ACTIVE_BUZZER_PIN = 12
PASSIVE_BUZZER_PIN = 16

ENABLE_PIR = True

# Trigger on a new successful temperature reading that rises
# by strictly more than this amount from the previous reading.
TEMP_RISE_THRESHOLD = 0.5

# Wait at least 2 seconds between DHT11 read attempts.
TEMP_READ_INTERVAL = 2.1

EXIT_DELAY = 10
ENTRY_DELAY = 10
WRONG_PIN_LIMIT = 3

PHONE_NUMBER_FILE = "phone_number.txt"
SMS_ENABLED_FILE = "sms_enabled.txt"

sms_enabled = False
sms_phone_number = None
speaker = None


# ==================================================
# SMS SETTINGS
# ==================================================

def load_sms_settings():
    """Load the saved phone number and SMS enabled setting."""
    global sms_enabled, sms_phone_number

    try:
        with open(PHONE_NUMBER_FILE, "r", encoding="utf-8") as file:
            sms_phone_number = file.read().strip() or None
    except FileNotFoundError:
        sms_phone_number = None

    try:
        with open(SMS_ENABLED_FILE, "r", encoding="utf-8") as file:
            sms_enabled = file.read().strip() == "1"
    except FileNotFoundError:
        sms_enabled = False


def enter_phone_number(keypad, lcd):
    """Save a 10-digit phone number and ask whether SMS should be enabled."""
    global sms_enabled, sms_phone_number

    number = ""
    lcd.display("Phone number", "Enter 10 digits")

    while len(number) < 10:
        key = keypad.get_key()

        if key.isdigit():
            number += key
            lcd.display("Phone number", "*" * len(number))
        elif key == "*":
            number = ""
            lcd.display("Phone number", "Cleared")
            time.sleep(0.5)
            lcd.display("Phone number", "Enter 10 digits")

    sms_phone_number = number

    with open(PHONE_NUMBER_FILE, "w", encoding="utf-8") as file:
        file.write(sms_phone_number)

    lcd.display("Enable SMS?", "1=Yes 0=No")

    while True:
        key = keypad.get_key()

        if key == "1":
            sms_enabled = True
            break
        if key == "0":
            sms_enabled = False
            break

    with open(SMS_ENABLED_FILE, "w", encoding="utf-8") as file:
        file.write("1" if sms_enabled else "0")

    lcd.display("SMS enabled" if sms_enabled else "SMS disabled", "")
    time.sleep(1)


# ==================================================
# GPIO, LOGGING, AND NOTIFICATIONS
# ==================================================

def setup_gpio():
    global speaker

    GPIO.setwarnings(False)
    GPIO.setmode(GPIO.BCM)

    if ENABLE_PIR:
        GPIO.setup(PIR_PIN, GPIO.IN, pull_up_down=GPIO.PUD_DOWN)

    GPIO.setup(ACTIVE_BUZZER_PIN, GPIO.OUT)
    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.LOW)

    GPIO.setup(PASSIVE_BUZZER_PIN, GPIO.OUT)
    GPIO.output(PASSIVE_BUZZER_PIN, GPIO.LOW)

    speaker = GPIO.PWM(PASSIVE_BUZZER_PIN, 1000)


def log_event(message):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {message}"
    print(line)

    try:
        with open("alarm_log.txt", "a", encoding="utf-8") as file:
            file.write(line + "\n")
    except OSError as error:
        print(f"[LOG ERROR] {error}")


def notify(message):
    """Attempt Discord and SMS separately so one failure doesn't block the other."""
    try:
        sendDiscordMessage(message)
    except Exception as error:
        print(f"[DISCORD ERROR] {error}")

    if sms_enabled and sms_phone_number:
        try:
            sendTextMessage(message, sms_phone_number)
        except Exception as error:
            print(f"[SMS ERROR] {error}")


# ==================================================
# SENSORS
# ==================================================

class DHT11Sensor:
    def __init__(self, rise_threshold=TEMP_RISE_THRESHOLD):
        self.sensor = adafruit_dht.DHT11(
            board.D4,
            use_pulseio=False,
        )
        self.rise_threshold = float(rise_threshold)
        self.current_temp = None
        self.previous_temp = None
        self.humidity = None
        self.new_reading = False
        self.next_read_time = 0.0

    def read_temperature(self):
        """Read at the configured interval, keeping the last valid values."""
        self.new_reading = False
        now = time.monotonic()

        if now < self.next_read_time:
            return self.current_temp

        self.next_read_time = now + TEMP_READ_INTERVAL

        try:
            temperature = self.sensor.temperature
            humidity = self.sensor.humidity

            if temperature is not None:
                self.previous_temp = self.current_temp
                self.current_temp = float(temperature)
                self.new_reading = True

            if humidity is not None:
                self.humidity = float(humidity)

        except (RuntimeError, OSError) as error:
            log_event(f"DHT11 read failed: {error}")

        return self.current_temp

    def temperature_delta(self):
        if self.current_temp is None or self.previous_temp is None:
            return None
        return self.current_temp - self.previous_temp

    def sudden_rise(self):
        delta = self.temperature_delta()
        return (
            self.new_reading
            and delta is not None
            and delta > self.rise_threshold
        )

    def close(self):
        try:
            self.sensor.exit()
        except Exception:
            pass


class MotionSensor:
    def detected(self):
        return ENABLE_PIR and GPIO.input(PIR_PIN) == GPIO.HIGH


# ==================================================
# BUZZER AND LOCKDOWN
# ==================================================

def short_beep():
    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.HIGH)
    time.sleep(0.1)
    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.LOW)


def enter_lockdown(lcd):
    log_event("LOCKDOWN MODE")
    notify("🚨 LOCKDOWN MODE: incorrect PIN attempt limit reached")

    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.HIGH)

    if speaker is not None:
        speaker.start(50)

    while True:
        lcd.display("LOCKDOWN", "OWNER ALERTED")
        time.sleep(1)


# ==================================================
# MENUS AND ARMING
# ==================================================

def resolve_menu_choice(keypad, lcd, choice):
    """Handle PIN changes and SMS setup before returning a system mode."""
    while choice in ("CHANGE_PIN", "PHONE_SETUP"):
        if choice == "CHANGE_PIN":
            result = keypad.change_password()
            if result == "LOCKDOWN":
                return "LOCKDOWN"

        elif choice == "PHONE_SETUP":
            enter_phone_number(keypad, lcd)

        choice = keypad.security_menu()

    return choice


def arm_countdown(keypad, lcd, starting_mode):
    """Exit delay with keypad polling; a valid PIN cancels arming."""
    mode = starting_mode
    remaining = EXIT_DELAY
    entered_pin = ""
    wrong_attempts = 0
    next_tick = time.monotonic() + 1.0

    lcd.display("Arming...", f"PIN: {remaining}s")

    while remaining > 0:
        key = keypad.get_key_nowait()

        if key is not None:
            if key.isdigit():
                entered_pin += key
                lcd.display("Enter PIN then #", "*" * len(entered_pin))

            elif key == "*":
                entered_pin = ""
                lcd.display("PIN Cleared", "")
                time.sleep(0.3)

            elif key == "#":
                if entered_pin == keypad.password:
                    log_event("Arming cancelled by valid PIN")
                    entered_pin = ""

                    mode = resolve_menu_choice(
                        keypad,
                        lcd,
                        keypad.security_menu(),
                    )

                    if mode in ("DISARMED", "LOCKDOWN"):
                        return mode

                    remaining = EXIT_DELAY
                    next_tick = time.monotonic() + 1.0
                    lcd.display("Arming...", f"PIN: {remaining}s")
                    continue

                entered_pin = ""
                wrong_attempts += 1
                lcd.display("Wrong PIN", f"Attempt {wrong_attempts}")
                time.sleep(0.5)

                if wrong_attempts >= WRONG_PIN_LIMIT:
                    return "LOCKDOWN"

                lcd.display("Arming...", f"PIN: {remaining}s")

        now = time.monotonic()

        if now >= next_tick:
            remaining -= 1
            short_beep()

            if remaining > 0:
                lcd.display("Arming...", f"PIN: {remaining}s")

            next_tick = now + 1.0

        time.sleep(0.02)

    return mode


# ==================================================
# TEMPERATURE DISPLAY AND TRIGGER COLLECTION
# ==================================================

def update_sensor_display(lcd, temp_sensor):
    if temp_sensor.current_temp is None:
        temp_text = "--"
    else:
        temp_text = f"{temp_sensor.current_temp:.1f}"

    if temp_sensor.humidity is None:
        humidity_text = "--"
    else:
        humidity_text = f"{temp_sensor.humidity:.0f}"

    delta = temp_sensor.temperature_delta()
    delta_text = "--" if delta is None else f"{delta:+.1f}"

    lcd.display(
        f"Temp:{temp_text} C",
        f"H:{humidity_text}% dT:{delta_text}",
    )


def report_temperature_reading(temp_sensor):
    if temp_sensor.current_temp is None:
        return

    if temp_sensor.humidity is None:
        log_event(
            f"Sensor reading: {temp_sensor.current_temp:.1f} C, "
            "humidity unavailable"
        )
    else:
        log_event(
            f"Sensor reading: {temp_sensor.current_temp:.1f} C, "
            f"{temp_sensor.humidity:.1f}% humidity"
        )


def collect_triggers(
    motion_sensor,
    temp_sensor,
    detected_triggers,
    trigger_details,
):
    """Check both sensors and record each trigger once."""
    if motion_sensor.detected() and "MOTION" not in detected_triggers:
        detected_triggers.add("MOTION")
        trigger_details["MOTION"] = "Motion sensor detected movement."
        log_event("MOTION detected")
        notify("🚨 Motion detected")

    if temp_sensor.sudden_rise() and "TEMP_RISE" not in detected_triggers:
        delta = temp_sensor.temperature_delta()
        detail = (
            f"Temperature rose from {temp_sensor.previous_temp:.1f} C "
            f"to {temp_sensor.current_temp:.1f} C "
            f"({delta:+.1f} C); trigger is > "
            f"{TEMP_RISE_THRESHOLD:.1f} C."
        )
        detected_triggers.add("TEMP_RISE")
        trigger_details["TEMP_RISE"] = detail
        log_event("TEMP_RISE detected")
        log_event(detail)
        notify(f"🚨 Temperature rise: {detail}")


def monitor_for_first_trigger(lcd, motion_sensor, temp_sensor):
    """Monitor both sensors until at least one trigger is found."""
    detected_triggers = set()
    trigger_details = {}
    next_lcd_update = 0.0

    while not detected_triggers:
        temp_sensor.read_temperature()

        if temp_sensor.new_reading:
            report_temperature_reading(temp_sensor)

        now = time.monotonic()
        if now >= next_lcd_update:
            update_sensor_display(lcd, temp_sensor)
            next_lcd_update = now + 1.0

        collect_triggers(
            motion_sensor,
            temp_sensor,
            detected_triggers,
            trigger_details,
        )

        if not detected_triggers:
            time.sleep(0.2)

    return detected_triggers, trigger_details


# ==================================================
# ENTRY DELAY WITH PIN INPUT AND SENSOR CHECKS
# ==================================================

def run_entry_delay(
    keypad,
    lcd,
    motion_sensor,
    temp_sensor,
    detected_triggers,
    trigger_details,
):
    """Poll the keypad and sensors during the entry countdown."""
    entered_pin = ""
    wrong_attempts = 0
    remaining = ENTRY_DELAY
    next_tick = time.monotonic() + 1.0

    lcd.display("Entry Delay", f"PIN: {remaining}s")

    while remaining > 0:
        temp_sensor.read_temperature()

        if temp_sensor.new_reading:
            report_temperature_reading(temp_sensor)

        collect_triggers(
            motion_sensor,
            temp_sensor,
            detected_triggers,
            trigger_details,
        )

        key = keypad.get_key_nowait()

        if key is not None:
            if key.isdigit():
                entered_pin += key
                lcd.display("Enter PIN then #", "*" * len(entered_pin))

            elif key == "*":
                entered_pin = ""
                lcd.display("PIN Cleared", "")
                time.sleep(0.3)

            elif key == "#":
                if entered_pin == keypad.password:
                    log_event("Entry delay cancelled by valid PIN")
                    notify("✅ Alarm cancelled with valid PIN")
                    lcd.display("System", "Disarmed")
                    return "DISARMED"

                entered_pin = ""
                wrong_attempts += 1
                lcd.display("Wrong PIN", f"Attempt {wrong_attempts}")
                time.sleep(0.5)

                if wrong_attempts >= WRONG_PIN_LIMIT:
                    return "LOCKDOWN"

                lcd.display("Entry Delay", f"PIN: {remaining}s")

        now = time.monotonic()

        if now >= next_tick:
            remaining -= 1
            short_beep()

            if remaining > 0:
                lcd.display("Entry Delay", f"PIN: {remaining}s")

            next_tick = now + 1.0

        time.sleep(0.02)

    return "ALARM"


# ==================================================
# ALARM RESPONSE
# ==================================================

def wait_for_disarm(keypad, lcd):
    log_event("ALARM ACTIVATED")
    notify("🚨 ALARM ACTIVATED")

    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.HIGH)

    if speaker is not None:
        speaker.start(50)

    lcd.display("ALARM ACTIVE", "Enter PIN")
    result = keypad.disarm()

    GPIO.output(ACTIVE_BUZZER_PIN, GPIO.LOW)

    if speaker is not None:
        speaker.stop()

    if result == "DISARMED":
        lcd.display("System", "Disarmed")
        log_event("System Disarmed")
        notify("✅ System disarmed")
        time.sleep(1)

    return result


# ==================================================
# MAIN LOOP
# ==================================================

def run_alarm_system():
    lcd = LCD()
    keypad = AlarmKeypad(lcd)
    motion_sensor = MotionSensor()
    temp_sensor = DHT11Sensor(TEMP_RISE_THRESHOLD)

    try:
        log_event("Keypad initialized")
        log_event(
            "PIR monitoring enabled"
            if ENABLE_PIR
            else "PIR monitoring disabled"
        )
        log_event(
            "SMS notifications enabled"
            if sms_enabled and sms_phone_number
            else "SMS notifications disabled"
        )

        mode = keypad.authenticate()

        while True:
            mode = resolve_menu_choice(keypad, lcd, mode)

            if mode == "LOCKDOWN":
                enter_lockdown(lcd)

            if mode == "DISARMED":
                lcd.display("System", "Disarmed")
                mode = keypad.security_menu()
                continue

            mode = arm_countdown(keypad, lcd, mode)

            if mode == "LOCKDOWN":
                enter_lockdown(lcd)

            if mode == "DISARMED":
                continue

            lcd.display("System Armed", mode)
            log_event(f"System armed: {mode}")
            notify(f"Alarm armed: {mode}")

            detected_triggers, trigger_details = monitor_for_first_trigger(
                lcd,
                motion_sensor,
                temp_sensor,
            )

            delay_result = run_entry_delay(
                keypad,
                lcd,
                motion_sensor,
                temp_sensor,
                detected_triggers,
                trigger_details,
            )

            if delay_result == "LOCKDOWN":
                enter_lockdown(lcd)

            if delay_result == "DISARMED":
                mode = keypad.security_menu()
                continue

            for trigger_name in sorted(detected_triggers):
                detail = trigger_details.get(trigger_name, "")
                log_event(f"Trigger confirmed: {trigger_name}. {detail}")

            log_event("Intrusion Detected")
            result = wait_for_disarm(keypad, lcd)

            if result == "LOCKDOWN":
                enter_lockdown(lcd)

            mode = keypad.security_menu()

    finally:
        temp_sensor.close()


# ==================================================
# START AND CLEANUP
# ==================================================

try:
    setup_gpio()
    load_sms_settings()
    log_event("System Started")
    notify("Home Alarm System Started")
    run_alarm_system()

except KeyboardInterrupt:
    print("\nProgram stopped")

finally:
    try:
        GPIO.output(ACTIVE_BUZZER_PIN, GPIO.LOW)
    except Exception:
        pass

    if speaker is not None:
        try:
            speaker.stop()
        except Exception:
            pass

    GPIO.cleanup()
    print("GPIO cleaned up")
