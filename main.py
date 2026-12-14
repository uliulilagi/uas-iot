import network
import time
import machine
import ujson
import urequests
from machine import Pin, ADC
from umqtt.simple import MQTTClient

NIM = "12345678"
WIFI_SSID = "uliaja"
WIFI_PASS = "uliyangcantik"

MQTT_BROKER = "broker.emqx.io"
MQTT_PORT = 1883
TOPIC_TELEMETRY = f"trjt/uas/{NIM}/telemetry".encode()
TOPIC_POMPA = f"trjt/uas/{NIM}/pompa".encode()

GITHUB_VERSION_URL = "https://raw.githubusercontent.com/USERNAME/REPO/main/version.json"
GITHUB_CODE_URL = "https://raw.githubusercontent.com/USERNAME/REPO/main/main.py"
LOCAL_VERSION = "1.0"

echo = Pin(34, Pin.IN)
trig = Pin(32, Pin.OUT)

soil_ao = ADC(Pin(35))
soil_ao.atten(ADC.ATTN_11DB)
soil_do = Pin(33, Pin.IN)

pompa = Pin(25, Pin.OUT)
pompa.value(0)

led_hijau = Pin(27, Pin.OUT)
led_hijau.value(0)

status_pompa = False
manual_mode = False
manual_start_time = 0

last_telemetry_time = 0
last_led_toggle = 0
led_state = 0

mqtt_blink_active = False
mqtt_blink_count = 0
last_mqtt_blink = 0

def cek_ota():
    print(f"[OTA] Versi Lokal: {LOCAL_VERSION}. Mengecek pembaruan di GitHub...")
    try:
        res = urequests.get(GITHUB_VERSION_URL)
        if res.status_code == 200:
            data = ujson.loads(res.text)
            remote_version = str(data.get("version", LOCAL_VERSION))
            res.close()
            
            if remote_version != LOCAL_VERSION:
                print(f"[OTA] Versi baru ditemukan ({remote_version})! Mengunduh kode...")
                code_res = urequests.get(GITHUB_CODE_URL)
                if code_res.status_code == 200:
                    with open("main.py", "w") as f:
                        f.write(code_res.text)
                    code_res.close()
                    print("[OTA] Pembaruan selesai! Merestart ESP32...")
                    time.sleep(1)
                    machine.reset()
            else:
                print("[OTA] Sistem sudah menggunakan versi terbaru.")
        else:
            res.close()
    except Exception as e:
        print("[OTA] Melewati cek OTA:", e)

def connect_wifi():
    wlan = network.WLAN(network.STA_IF)
    
    if wlan.isconnected():
        print("WiFi Sudah Terhubung! IP:", wlan.ifconfig()[0])
        led_hijau.value(0)
        return

    wlan.active(False)
    time.sleep(0.1)
    wlan.active(True)
    time.sleep(0.1)

    try:
        wlan.config(pm=0)
    except:
        pass

    print("Menghubungkan ke WiFi...", end="")
    
    while True:
        try:
            wlan.connect(WIFI_SSID, WIFI_PASS)
            break
        except OSError:
            wlan.active(False)
            time.sleep(0.2)
            wlan.active(True)
            time.sleep(0.2)

    detik_tunggu = 0
    while not wlan.isconnected():
        led_hijau.value(not led_hijau.value())
        time.sleep(0.2)
        detik_tunggu += 0.2
        print(".", end="")
        
        if detik_tunggu >= 10:
            print("\nMengulang koneksi WiFi...", end="")
            wlan.active(False)
            time.sleep(0.2)
            wlan.active(True)
            time.sleep(0.2)
            try:
                wlan.connect(WIFI_SSID, WIFI_PASS)
            except OSError:
                pass
            detik_tunggu = 0

    print("\nWiFi Terhubung! IP:", wlan.ifconfig()[0])
    led_hijau.value(0)

def baca_tinggi_tanaman():
    trig.value(0)
    time.sleep_us(2)
    trig.value(1)
    time.sleep_us(10)
    trig.value(0)
    
    try:
        durasi = machine.time_pulse_us(echo, 1, 30000)
        if durasi < 0:
            jarak = 50.0
        else:
            jarak = (durasi * 0.0343) / 2
    except:
        jarak = 50.0
        
    tinggi = 50.0 - jarak
    return round(max(0.0, min(50.0, tinggi)), 1)

def baca_kelembapan():
    nilai_adc = soil_ao.read()
    adc_kering = 4095
    adc_basah = 1200
    persen = ((adc_kering - nilai_adc) / (adc_kering - adc_basah)) * 100.0
    return round(max(0.0, min(100.0, persen)), 1)

def mqtt_callback(topic, msg):
    global manual_mode, manual_start_time, status_pompa
    pesan = msg.decode().strip().upper()
    print(f"[MQTT IN] Topik: {topic.decode()} | Payload: {pesan}")
    
    if topic == TOPIC_POMPA and pesan in ["ON", "1", "TRUE"]:
        print("[MANUAL] Pompa diaktifkan via MQTT/Dashboard selama 10 detik!")
        manual_mode = True
        manual_start_time = time.ticks_ms()
        status_pompa = True
        pompa.value(1)

def kontrol_pompa(tinggi, kelembapan):
    global status_pompa, manual_mode
    
    if tinggi < 10:
        th_on, th_off = 65, 75
    elif tinggi < 20:
        th_on, th_off = 55, 65
    elif tinggi < 30:
        th_on, th_off = 45, 55
    else:
        th_on, th_off = 40, 50

    if manual_mode:
        if time.ticks_diff(time.ticks_ms(), manual_start_time) >= 10000:
            print("[MANUAL] 10 detik selesai. Kembali ke mode otomatis.")
            manual_mode = False
            status_pompa = False
            pompa.value(0)
        else:
            status_pompa = True
            pompa.value(1)
            return th_on

    if kelembapan < th_on:
        status_pompa = True
    elif kelembapan >= th_off:
        status_pompa = False
        
    pompa.value(1 if status_pompa else 0)
    return th_on

def update_led():
    global last_led_toggle, led_state, mqtt_blink_active, mqtt_blink_count, last_mqtt_blink
    now = time.ticks_ms()
    
    if manual_mode:
        led_hijau.value(1)
        return

    if mqtt_blink_active:
        if time.ticks_diff(now, last_mqtt_blink) >= 250:
            last_mqtt_blink = now
            led_state = not led_state
            led_hijau.value(led_state)
            mqtt_blink_count += 1
            if mqtt_blink_count >= 8:
                mqtt_blink_active = False
                mqtt_blink_count = 0
        return

    if time.ticks_diff(now, last_led_toggle) >= 1000:
        last_led_toggle = now
        led_state = not led_state
        led_hijau.value(led_state)

connect_wifi()
cek_ota()

client_id = f"esp32_{NIM}_{time.ticks_ms()}"
client = MQTTClient(client_id, MQTT_BROKER, port=MQTT_PORT)
client.set_callback(mqtt_callback)
client.connect()
client.subscribe(TOPIC_POMPA)
print(f"Terhubung ke EMQX ({MQTT_BROKER})! Subscribe: {TOPIC_POMPA.decode()}")

while True:
    try:
        client.check_msg()
        
        tinggi = baca_tinggi_tanaman()
        kelembapan = baca_kelembapan()
        threshold = kontrol_pompa(tinggi, kelembapan)
        
        update_led()
        
        now = time.ticks_ms()
        if time.ticks_diff(now, last_telemetry_time) >= 3000:
            last_telemetry_time = now
            
            data_kirim = ujson.dumps({
                "versi": LOCAL_VERSION,
                "tinggi_tanaman": tinggi,
                "kelembapan": kelembapan,
                "status_pompa": "ON" if status_pompa else "OFF",
                "threshold_aktif": threshold
            })
            
            client.publish(TOPIC_TELEMETRY, data_kirim)
            print(f"[PUBLISH -> {TOPIC_TELEMETRY.decode()}] {data_kirim}")
            
            mqtt_blink_active = True
            mqtt_blink_count = 0
            last_mqtt_blink = now
            
        time.sleep_ms(50)
        
    except Exception as e:
        print("Koneksi terputus, menyambungkan ulang...", e)
        time.sleep(2)
        connect_wifi()
        client.connect()
        client.subscribe(TOPIC_POMPA)
