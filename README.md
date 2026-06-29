# Radex Obsidian 2 PoC

Справка по извлечённым из официального **RadexDC** (macOS) строкам и UUID: [../docs/radexdc-macos-binary-strings.md](../docs/radexdc-macos-binary-strings.md).

Минимальный PoC для самостоятельной интеграции `Radex Obsidian 2`:

- USB-режим (Windows-драйвер указывает на `VID_ABBA:PID_A00A`, `115200 8N1`)
- BLE-режим (по следам `RadexDC.app`: сервисы/характеристики `Obsidian`)

## Установка

```bash
cd poc
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## USB (serial)

Скан портов и поиск устройства по VID/PID:

```bash
python radex_poc.py usb scan
```

Открыть порт и слушать сырые данные:

```bash
python radex_poc.py usb io --port /dev/tty.usbserial-XXXX --read-seconds 15
```

Отправить произвольный hex-пакет и прочитать ответ:

```bash
python radex_poc.py usb io --port /dev/tty.usbserial-XXXX --send-hex "AA 01 00 FF" --read-seconds 5
```

ES/RPC режим для `Obsidian` (ping + `MIS.med`):

```bash
python radex_poc.py esrpc --port /dev/tty.usbserial-XXXX --baud 115200 --timeout 1.5 --rpc-timeout 2.0 --addr 0xFF --interval 1.0 --hex-dump
```

## USB raw (macOS/Linux, without tty)

Если устройство подключено по USB, но не появляется как `/dev/cu.*`, используй raw USB режим:

```bash
python radex_poc.py usbraw scan
python radex_poc.py usbraw probe
python radex_poc.py usbraw io --send-hex "AA 01 00 FF" --read-seconds 3
```

Дополнительно можно переопределить VID/PID:

```bash
python radex_poc.py usbraw scan --vid 0xABBA --pid 0xA00A
```

Если `usbraw io` дает timeout на записи, посмотри полную раскладку интерфейсов:

```bash
python radex_poc.py usbraw probe
```

и попробуй другую пару `--interface/--alt`, а также выравнивание длины:

```bash
python radex_poc.py usbraw io --send-hex "AA55" --interface 0 --alt 0 --pad-to 64
```

Для устройств на базе CP210x можно явно инициализировать UART перед обменом:

```bash
python radex_poc.py usbraw cp210-init --interface 0
python radex_poc.py usbraw io --send-hex "AA55" --interface 0 --pad-to 64 --cp210-init
```

## BLE

Скан BLE-устройств:

```bash
python radex_poc.py ble scan --seconds 10
```

Подключение, вывод GATT, попытки чтения, подписка на notify:

```bash
python radex_poc.py ble probe --target auto --notify-seconds 20
# или конкретно по адресу/имени:
python radex_poc.py ble probe --target "B36CF064-7BEC-B7BE-5A41-F004ACF09494"
```

Логирование и авто-переподключение:

```bash
python radex_poc.py ble probe --target auto --scan-seconds 10 --notify-seconds 30 --reconnect-attempts 3 --log-file ble.log
```

## Что делает скрипт в BLE probe

- подключается к устройству;
- печатает все сервисы и характеристики;
- читает все характеристики с флагом `read`;
- дополнительно пробует читать семейство UUID `FE641600..FE641611-B5A3-F393-E0A9-E50E24DCCA9E`;
- подписывается на все характеристики с `notify` и логирует сырые кадры в hex.

## Зачем это полезно

Это не декодер протокола, а инструмент для:

- быстрого подтверждения канала связи (USB/BLE);
- сбора сырого трафика для реверса формата пакетов;
- проверки гипотез по командам, CRC8 и структурам blob.
