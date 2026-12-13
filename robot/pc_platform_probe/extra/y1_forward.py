"""y1: временный проброс 127.0.0.1:502 -> 127.0.0.1:504 (порт Modbus Virtual Robot).

Нужен, если клиент умеет ходить только на стандартный порт 502. Слушает только локальный адрес,
пишет в консоль каждое подключение и сам завершается через заданное число секунд.

Запуск: python y1_forward.py [секунд]
"""

import asyncio
import sys

LISTEN = ("127.0.0.1", 502)
TARGET = ("127.0.0.1", 504)


def frames(data: bytes):
    """Разбор Modbus TCP: транзакция, unit, функция и тело (кадры считаются целыми в пакете)."""
    while len(data) >= 8:
        size = 6 + int.from_bytes(data[4:6], "big")
        frame, data = data[:size], data[size:]
        yield (f"tid={int.from_bytes(frame[:2], 'big')} unit={frame[6]} fc={frame[7]} body={frame[8:40].hex(' ')}")


async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, name: str) -> None:
    total = 0
    try:
        while data := await reader.read(4096):
            total += len(data)
            for frame in frames(data):
                print(f"{name}: {frame}", flush=True)
            writer.write(data)
            await writer.drain()
    except ConnectionError as exc:
        print(f"{name}: обрыв: {exc}", flush=True)
    finally:
        print(f"{name}: передано {total} байт", flush=True)
        writer.close()


async def handle(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
    print(f"подключение от {client_writer.get_extra_info('peername')}", flush=True)
    server_reader, server_writer = await asyncio.open_connection(*TARGET)
    await asyncio.gather(
        pump(client_reader, server_writer, "клиент->VRC"),
        pump(server_reader, client_writer, "VRC->клиент"),
    )


async def main(seconds: float) -> None:
    server = await asyncio.start_server(handle, *LISTEN)
    print(f"слушаю {LISTEN[0]}:{LISTEN[1]} -> {TARGET[1]}, {seconds:.0f} с", flush=True)
    async with server:
        await asyncio.sleep(seconds)
    print("проброс закрыт", flush=True)


if __name__ == "__main__":
    asyncio.run(main(float(sys.argv[1]) if len(sys.argv) > 1 else 60.0))
