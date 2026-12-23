"""Приём одного полного ответа MCP3008 через аппаратный SPI GPIO Zero."""

from gpiozero import MCP3008

from raspberry.errors import SensorReadError


class CheckedMCP3008(MCP3008):
    """Адаптер к GPIO Zero 2.0.1 для настройки скорости и проверки длины кадра."""

    def __init__(self, *, channel: int, port: int, device: int, speed: int):
        super().__init__(channel=channel, port=port, device=device)
        try:
            self._spi.clock_mode = 0
            self._spi.rate = speed
        except BaseException:
            self.close()
            raise

    def _read(self) -> int:
        # Стандартный _read сразу отбрасывает первый байт. До преобразования
        # проверяем весь кадр, чтобы короткий ответ не стал ложным показанием.
        reply = self._spi.transfer(self._send())
        if len(reply) != 3 or any(type(b) is not int or not 0 <= b <= 255 for b in reply):
            raise SensorReadError("MCP3008: неполный или повреждённый ответ SPI")
        return self._words_to_int(reply[-2:], self.bits)
