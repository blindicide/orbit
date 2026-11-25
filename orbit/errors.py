class OrbitError(Exception):
    """A defined execution, decoding, or resource failure."""


class MemoryFault(OrbitError):
    pass


class DecodeError(OrbitError):
    pass


class ArithmeticFault(OrbitError):
    pass


class ExecutionLimit(OrbitError):
    pass
