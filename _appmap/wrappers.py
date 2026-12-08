"""
The wrapt function wrappers used for instrumented functions.

They behave like the functions they wrap in the ways apps rely on, which the stock wrappers
don't: they can be copied and pickled, and weakref.WeakMethod works with the bound ones.
"""

import copy
import types
from typing import Any, Callable

from . import wrapt


# Pickles made by agents before wrapt was updated (4.0.0 and earlier) refer to
# _appmap.wrapt.wrappers._unpickle_functionwrapper instead, which no longer exists, so they can't
# be loaded. That's deliberate: pickles of functions aren't meant to outlive the processes sharing
# them, and they couldn't be loaded without the agent anyway.
def _resolve(modname: str, qualname: str) -> Any:
    """Return what qualname refers to in the module modname, binding it if it's a method."""
    owner, name, _ = wrapt.resolve_path(modname, qualname)
    return getattr(owner, name)


def _reduce_by_name(fn: Any) -> tuple:
    # Pickle by reference to the name fn is defined with, so unpickling finds whatever it refers to
    # then, which is the instrumented function if the agent is running. Unlike pickling a function,
    # don't require the name to refer to the same object: it doesn't when the function is
    # instrumented under other names, too (e.g. alias = func), or the wrapper isn't the attribute
    # (e.g. a static method, which is wrapped when it's looked up).
    return _resolve, (fn.__module__, fn.__qualname__)


def _supports_isinstance(cls: type) -> bool:
    # A typing.Protocol that isn't runtime-checkable raises TypeError from isinstance().
    return not getattr(cls, "_is_protocol", False) or getattr(cls, "_is_runtime_protocol", False)


class _InstrumentedMixin:
    """What both kinds of wrapper for an instrumented function have in common."""

    # Marks the wrapper as one of the agent's, so it's not instrumented again
    _appmap_instrumented = True

    __wrapped__: Any

    # Like functions and methods, copying returns the same object.
    def __copy__(self) -> Any:
        return self

    def __deepcopy__(self, memo: dict) -> Any:
        return self


# Marks the call to __init__ that follows __new__ recreating a method for WeakMethod
_REBOUND = object()


class BoundInstrumentedFunction(_InstrumentedMixin, wrapt.BoundFunctionWrapper):
    """An instrumented method bound to an object or class."""

    def __new__(cls, *args, **kwargs):
        # weakref.WeakMethod recreates a bound method by calling its type with the function (from
        # __func__) and what it's bound to, as with types.MethodType. Bind the function the way
        # Python would, a class method to the class. wrapt creates wrappers with more arguments.
        if len(args) == 2 and not kwargs:
            func, bound_to = args
            if isinstance(func, InstrumentedFunction):
                # pylint: disable-next=protected-access
                if func._self_binding == "classmethod":
                    return func.__get__(None, bound_to)
                return func.__get__(bound_to, type(bound_to))
            return types.MethodType(func, bound_to)
        return super().__new__(cls, *args, **kwargs)

    # The arguments are wrapt's, which passes them all positionally.
    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        wrapped: Any,
        instance: Any,
        wrapper: Any = _REBOUND,
        enabled: Any = None,
        binding: str = "callable",
        parent: Any = None,
        owner: Any = None,
    ):
        if wrapper is _REBOUND:
            # __new__ returned a wrapper wrapt has already set up, for WeakMethod.
            return
        # When a method is called through its class, wrapt checks whether the first argument is an
        # instance of the class, to tell whether it's the receiver. That raises for protocols that
        # aren't runtime-checkable, so make the check fail instead (nothing is an instance of an
        # empty tuple of classes): the receiver is then left in the arguments, whatever it is, and
        # recorded from there. See https://github.com/GrahamDumpleton/wrapt/issues/378
        if owner is not None and not _supports_isinstance(owner):
            owner = ()
        super().__init__(wrapped, instance, wrapper, enabled, binding, parent, owner)

    def __deepcopy__(self, memo: dict) -> Any:
        # Like a method, a deep copy is bound to a deep copy of the object. (A class or module
        # deep-copies to itself, so a method bound to one does, too.)
        bound_to = getattr(self.__wrapped__, "__self__", None)
        if bound_to is None:
            return self
        copied = copy.deepcopy(bound_to, memo)
        if copied is bound_to:
            return self
        return self._self_parent.__get__(copied, type(copied))

    def __reduce_ex__(self, protocol: int) -> Any:
        if isinstance(self.__wrapped__, types.MethodType):
            # Pickle like the wrapped method: as the attribute of the object it's bound to.
            return self.__wrapped__.__reduce_ex__(protocol)
        # It wraps a plain function: an instance method got through its class, or a static method.
        return _reduce_by_name(self.__wrapped__)

    @property
    def __func__(self) -> "InstrumentedFunction":
        # Like a method's __func__, return the function it binds: the instrumented one, so a
        # method recreated from it (e.g. by WeakMethod) is recorded, too.
        return self._self_parent


# Its methods are the wrapt protocol's, which pylint doesn't count.
class InstrumentedFunction(  # pylint: disable=too-few-public-methods
    _InstrumentedMixin, wrapt.FunctionWrapper
):
    """An instrumented function."""

    __bound_function_wrapper__ = BoundInstrumentedFunction

    def __reduce_ex__(self, protocol: int) -> tuple:
        return _reduce_by_name(self.__wrapped__)


def wrap(owner: Any, name: str, wrapper: Callable) -> InstrumentedFunction:
    """Replace the function called name in owner with an instrumented one, which calls wrapper."""
    return wrapt.wrap_object(owner, name, InstrumentedFunction, (wrapper,))
