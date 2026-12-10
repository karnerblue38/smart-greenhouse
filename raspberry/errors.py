"""Различимые ошибки конфигурации, оборудования и доставки."""


class ConfigurationError(ValueError):
    pass


class SensorReadError(RuntimeError):
    pass


class RetryableDeliveryError(RuntimeError):
    pass


class PermanentDeliveryError(RuntimeError):
    pass
