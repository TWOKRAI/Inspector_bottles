"""y2: маленький Modbus TCP-сервер на ПК, чтобы увидеть, доходит ли до него VRC.

Слушает только 127.0.0.1, понимает FC3, FC6, FC16, пишет каждый кадр в консоль и сам завершается.
Читаемые регистры отдают значение, равное своему адресу (0x1010 -> 0x1010), пока их не записали.

Запуск: python y2_server.py [секунд]
"""

import asyncio
import struct
import sys

HOST, PORT = "127.0.0.1", 5030
registers: dict[int, int] = {}


def answer(pdu: bytes) -> bytes:
    fc = pdu[0]
    if fc == 3:
        addr, count = struct.unpack(">HH", pdu[1:5])
        values = [registers.get(addr + i, addr + i) for i in range(count)]
        return struct.pack(f">BB{count}H", fc, count * 2, *values)
    if fc == 6:
        addr, value = struct.unpack(">HH", pdu[1:5])
        registers[addr] = value
        return pdu[:5]
    if fc == 16:
        addr, count = struct.unpack(">HH", pdu[1:5])
        for i, value in enumerate(struct.unpack(f">{count}H", pdu[6 : 6 + count * 2])):
            registers[addr + i] = value
        return pdu[:5]
    return bytes([fc | 0x80, 1])  # функция не поддерживается


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    print(f"подключение от {writer.get_extra_info('peername')}", flush=True)
    try:
        while True:
            head = await reader.readexactly(7)
            tid, proto, length, unit = struct.unpack(">HHHB", head)
            pdu = await reader.readexactly(length - 1)
            reply = answer(pdu)
            print(f"unit={unit} запрос={pdu.hex(' ')} ответ={reply.hex(' ')}", flush=True)
            writer.write(struct.pack(">HHHB", tid, proto, len(reply) + 1, unit) + reply)
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        print("клиент отключился", flush=True)
    finally:
        writer.close()


async def main(seconds: float) -> None:
    server = await asyncio.start_server(handle, HOST, PORT)
    print(f"слушаю {HOST}:{PORT}, {seconds:.0f} с", flush=True)
    async with server:
        await asyncio.sleep(seconds)
    print("сервер закрыт", flush=True)


if __name__ == "__main__":
    asyncio.run(main(float(sys.argv[1]) if len(sys.argv) > 1 else 60.0))
