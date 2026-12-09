"""Generate an AppMap"""
import json

from .event import Event
from .metadata import Metadata


# ClassMapDict needs to quack a little like a dict. If it's actually a
# subclass of dict, though, json tries to process it without calling
# our encoder. So, just implement the methods we need.
class ClassMapDict:
    def __init__(self):
        self._dict = {}

    def setdefault(self, k, default):
        return self._dict.setdefault(k, default)

    def values(self):
        return self._dict.values()


class ClassMapEntry:  # pylint: disable=too-few-public-methods
    # pylint: disable=redefined-builtin
    def __init__(self, name, type):
        self.name = name
        # `type` is a builtin, but the appmap attribute is named
        # `type`. So, ignore this warning, unless it turns out to
        # actually be a problem, of course.
        self.type = type

    def to_dict(self):
        return {k: v for k, v in vars(self).items() if v is not None}


class PackageEntry(ClassMapEntry):  # pylint: disable=too-few-public-methods
    def __init__(self, name):
        super().__init__(name, "package")
        self.children = ClassMapDict()


class ClassEntry(ClassMapEntry):  # pylint: disable=too-few-public-methods
    def __init__(self, name):
        super().__init__(name, "class")
        self.children = ClassMapDict()


class FuncEntry(ClassMapEntry):  # pylint: disable=too-few-public-methods
    def __init__(self, function):
        super().__init__(function.method_id, "function")
        self.location = "%s:%s" % (function.path, function.lineno)
        self.static = function.static
        self.labels = function.labels
        self.comment = function.comment


def classmap(recording):
    ret = ClassMapDict()
    for e in recording.events:
        try:
            if e.event != "call":
                continue

            packages, *classes = e.defined_class.rsplit(".", 1)
            # If there's only a single component in the name
            # (e.g. it's a module name), use it as a class.
            if len(classes) == 0:
                class_ = packages
                packages = []
            else:
                class_ = classes[0]
                packages = packages.split(".")

            children = ret
            for p in packages:
                entry = children.setdefault(p, PackageEntry(p))
                children = entry.children

            entry = children.setdefault(class_, ClassEntry(class_))
            children = entry.children

            loc = "%s:%s" % (e.path, e.lineno)
            children.setdefault(loc, FuncEntry(e.function))
        except AttributeError:
            # Event might not have a defined_class attribute;
            # SQL events for example are calls without it.
            # Ignore them when building the class map.
            continue

    return ret


def appmap(recording, metadata):
    appmap_metadata = Metadata()
    if metadata:
        appmap_metadata.update(metadata)

    return {
        "version": "1.9",
        "metadata": appmap_metadata,
        "events": recording.events,
        "classMap": list(classmap(recording).values()),
    }


class AppMapEncoder(json.JSONEncoder):
    def default(self, o):
        if isinstance(o, Event):
            return o.to_dict()
        if isinstance(o, ClassMapDict):
            return list(o.values())
        if isinstance(o, ClassMapEntry):
            return o.to_dict()

        try:
            return json.JSONEncoder.default(self, o)
        except TypeError:
            return str(o)


def dump(recording, metadata=None, indent=None):
    a = appmap(recording, metadata)
    return json.dumps(a, cls=AppMapEncoder, indent=indent)
