import network
import time
import json
import os
import socket
import struct

from machine import Pin, I2C
from umqtt.simple import MQTTClient

# ==========================================
# CONFIGURACION
# ==========================================

WIFI_SSID = "iPhone de Carlos javier"
WIFI_PASSWORD = "carlosMN1#"

# Solo hostname, sin mqtts:// ni :8883
MQTT_HOST = "e8df0f01.ala.us-east-1.emqxsl.com"
MQTT_PORT = 8883
MQTT_USER = "iotjp"
MQTT_PASSWORD = "JPardo20261*"
MQTT_TOPIC = b"estacion/mediciones"

DEVICE_ID = "esp32_001"
INTERVALO = 3
REINTENTO = 5

# Pines I2C del ESP32 (SDA = 21, SCL = 22)
I2C_SDA = 21
I2C_SCL = 22

PRESION_NIVEL_MAR = 1013.25  # hPa, para calcular altitud


# ==========================================
# DRIVER BMP280
# ==========================================

class BMP280:
    def __init__(self, i2c, addr=None):
        self.i2c = i2c
        dispositivos = i2c.scan()

        if addr is None:
            if 0x76 in dispositivos:
                addr = 0x76
            elif 0x77 in dispositivos:
                addr = 0x77
            else:
                raise OSError(
                    "BMP280 no encontrado. Dispositivos I2C: {}".format(
                        [hex(d) for d in dispositivos]
                    )
                )
        self.addr = addr

        chip_id = self.i2c.readfrom_mem(self.addr, 0xD0, 1)[0]
        if chip_id != 0x58:
            print("Aviso: chip id = 0x%02X (BMP280 = 0x58)" % chip_id)

        # Coeficientes de calibracion (24 bytes desde 0x88)
        cal = self.i2c.readfrom_mem(self.addr, 0x88, 24)
        (self.T1, self.T2, self.T3,
         self.P1, self.P2, self.P3, self.P4, self.P5,
         self.P6, self.P7, self.P8, self.P9) = struct.unpack(
            "<HhhHhhhhhhhh", cal
        )

        # ctrl_meas: temp x2, presion x16, modo normal
        self.i2c.writeto_mem(self.addr, 0xF4, bytes([0x57]))
        # config: standby 500 ms, filtro IIR x4
        self.i2c.writeto_mem(self.addr, 0xF5, bytes([0x88]))
        time.sleep_ms(100)

    def leer(self):
        d = self.i2c.readfrom_mem(self.addr, 0xF7, 6)
        adc_p = (d[0] << 12) | (d[1] << 4) | (d[2] >> 4)
        adc_t = (d[3] << 12) | (d[4] << 4) | (d[5] >> 4)

        # Temperatura (formula del datasheet de Bosch)
        v1 = (adc_t / 16384.0 - self.T1 / 1024.0) * self.T2
        v2 = ((adc_t / 131072.0 - self.T1 / 8192.0) ** 2) * self.T3
        t_fine = v1 + v2
        temperatura = t_fine / 5120.0

        # Presion
        v1 = t_fine / 2.0 - 64000.0
        v2 = v1 * v1 * self.P6 / 32768.0
        v2 = v2 + v1 * self.P5 * 2.0
        v2 = v2 / 4.0 + self.P4 * 65536.0
        v1 = (self.P3 * v1 * v1 / 524288.0 + self.P2 * v1) / 524288.0
        v1 = (1.0 + v1 / 32768.0) * self.P1
        if v1 == 0:
            raise OSError("Lectura de presion invalida")
        p = 1048576.0 - adc_p
        p = (p - v2 / 4096.0) * 6250.0 / v1
        v1 = self.P9 * p * p / 2147483648.0
        v2 = p * self.P8 / 32768.0
        p = p + (v1 + v2 + self.P7) / 16.0  # Pa

        return temperatura, p / 100.0  # C, hPa


def calcular_altitud(presion_hpa):
    return 44330.0 * (
        1.0 - (presion_hpa / PRESION_NIVEL_MAR) ** (1 / 5.255)
    )


# ==========================================
# CONECTAR WIFI
# ==========================================

def conectar_wifi():
    wifi = network.WLAN(network.STA_IF)
    wifi.active(True)

    if not wifi.isconnected():
        print("Conectando al Wi-Fi...")
        wifi.connect(WIFI_SSID, WIFI_PASSWORD)

        inicio = time.ticks_ms()

        while not wifi.isconnected():
            if time.ticks_diff(time.ticks_ms(), inicio) > 15000:
                raise OSError("Timeout de Wi-Fi")
            time.sleep_ms(500)

        print("Wi-Fi conectado:", wifi.ifconfig()[0])

    return wifi


# ==========================================
# GENERAR ID DE SESION
# ==========================================

def crear_session_id():
    identificador = os.urandom(12).hex()
    return "ses_{}_{}".format(DEVICE_ID, identificador)


# ==========================================
# COMPROBAR TCP
# ==========================================

def comprobar_tcp():
    direccion = socket.getaddrinfo(MQTT_HOST, MQTT_PORT)[0][-1]

    sock = socket.socket()
    sock.settimeout(10)

    try:
        sock.connect(direccion)
        print("Conexion TCP correcta")
    finally:
        sock.close()


# ==========================================
# CONECTAR MQTT
# ==========================================

def conectar_mqtt():
    print("Conectando a EMQX Cloud...")

    client_id = DEVICE_ID + "_" + os.urandom(4).hex()

    cliente = MQTTClient(
        client_id=client_id,
        server=MQTT_HOST,
        port=MQTT_PORT,
        user=MQTT_USER,
        password=MQTT_PASSWORD,
        keepalive=60,
        ssl=True,
        ssl_params={"server_hostname": MQTT_HOST}
    )

    cliente.connect()

    print("MQTT conectado correctamente")
    print("Topico:", MQTT_TOPIC)

    return cliente


# ==========================================
# LEER MEDICION REAL DEL SENSOR
# ==========================================

def generar_medicion(sensor, session_id):
    temperatura, presion = sensor.leer()

    return {
        "device_id": DEVICE_ID,
        "session_id": session_id,
        "temperatura": round(temperatura, 2),
        "presion": round(presion, 2),
        "altitud": round(calcular_altitud(presion), 1)
    }


# ==========================================
# PROGRAMA PRINCIPAL
# ==========================================

def main():
    session_id = crear_session_id()
    cliente = None
    contador = 0

    # Iniciar sensor una sola vez
    i2c = I2C(0, scl=Pin(I2C_SCL), sda=Pin(I2C_SDA), freq=100000)
    sensor = BMP280(i2c)
    print("BMP280 encontrado en", hex(sensor.addr))

    print("==============================")
    print("WEATHER STATION - ESP32 + BMP280")
    print("Sesion:", session_id)
    print("Intervalo:", INTERVALO, "segundos")
    print("==============================")

    try:
        while True:
            # Leer el sensor primero: si falla, no se toca la conexion MQTT
            try:
                medicion = generar_medicion(sensor, session_id)
            except OSError as error:
                print("Error leyendo BMP280:", repr(error))
                print("Revisa el cableado. Reintentando...")
                time.sleep(REINTENTO)
                continue

            try:
                # Verificar conexion Wi-Fi
                conectar_wifi()

                # Conectar MQTT si es necesario
                if cliente is None:
                    comprobar_tcp()
                    cliente = conectar_mqtt()

                # Publicar MQTT
                mensaje = json.dumps(medicion)
                cliente.publish(MQTT_TOPIC, mensaje, qos=0)

                contador += 1

                print("------------------------------")
                print("Medicion numero:", contador)
                print("Temperatura:", medicion["temperatura"], "C")
                print("Presion:", medicion["presion"], "hPa")
                print("Altitud:", medicion["altitud"], "m")
                print("MQTT: publicado")
                print("------------------------------")

                time.sleep(INTERVALO)

            except KeyboardInterrupt:
                raise

            except Exception as error:
                print("ERROR:", repr(error))

                if cliente is not None:
                    try:
                        cliente.disconnect()
                    except Exception:
                        pass

                cliente = None

                # Error de autenticacion: hay que corregir credenciales
                if (
                    error.__class__.__name__ == "MQTTException"
                    and error.args
                    and error.args[0] == 4
                ):
                    print("EMQX rechazo el usuario o la clave MQTT.")
                    print("Corrige las credenciales y reinicia.")
                    break

                print("Reintentando en", REINTENTO, "segundos...")
                time.sleep(REINTENTO)

    except KeyboardInterrupt:
        print("Detenido manualmente")

    finally:
        if cliente is not None:
            try:
                cliente.disconnect()
            except Exception:
                pass

        print("Sesion finalizada")
        print("Total de publicaciones:", contador)


# ==========================================
# EJECUTAR
# ==========================================

main()