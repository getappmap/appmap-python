"""Test recording functions called and defined in various ways."""
# pylint: disable=missing-function-docstring, import-outside-toplevel

import gc
import json
import os
import weakref
from shutil import copy, copytree
from threading import Thread

import pytest

import appmap
from _appmap.configuration import Config
from _appmap.event import Event
from _appmap.recorder import Recorder, ThreadRecorder
from _appmap.wrapt import FunctionWrapper

from .normalize import normalize_appmap, remove_line_numbers


def _call_modfunc(q):
    r = appmap.Recording()
    with r:
        f = q.get()
        f()
    events = r.events
    assert len(events) == 2
    assert events[0].event == "call"
    assert events[0].method_id == "modfunc"


@pytest.mark.appmap_enabled
@pytest.mark.usefixtures("with_data_dir")
class TestRecordingWhenEnabled:
    def test_recording_works(self, with_data_dir):
        expected_path = os.path.join(with_data_dir, "expected.appmap.json")
        with open(expected_path, encoding="utf-8") as f:
            expected_appmap = json.load(f)

        r = appmap.Recording()

        with r:
            from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
                ExampleClass,
            )

            ExampleClass.static_method()
            ExampleClass.class_method()
            ExampleClass().instance_method()
            ExampleClass.what_time_is_it()
            try:
                ExampleClass().test_exception()
            except:  # pylint: disable=bare-except  # noqa: E722
                pass
            ExampleClass.call_yaml()

        generated_appmap = normalize_appmap(appmap.generation.dump(r))
        assert (
            remove_line_numbers(generated_appmap) == expected_appmap
        ), f"expected path {expected_path}"

    def test_recording_clears(self):
        #  pylint: disable=import-error
        from example_class import ExampleClass  # pyright: ignore[reportMissingImports]
        #  pylint: enable=import-error

        rec = appmap.Recording()
        with rec:
            ExampleClass.static_method()

        # fresh recording shouldn't contain previous traces
        rec = appmap.Recording()
        with rec:
            ExampleClass.class_method()

        assert rec.events[0].method_id == "class_method"

        # but it can be added to
        with rec:
            ExampleClass().instance_method()

        assert rec.events[2].method_id == "instance_method"

    def test_recording_shallow(self):
        #  pylint: disable=import-error
        from example_class import ExampleClass  # pyright: ignore[reportMissingImports]
        #  pylint: enable=import-error

        rec = appmap.Recording()
        with rec:
            ExampleClass.class_method()
            ExampleClass().instance_method()
            ExampleClass.class_method()
            ExampleClass().instance_method()

        assert len(rec.events) == 8

    def test_recording_wrapped(self):
        #  pylint: disable=import-error
        from example_class import ExampleClass  # pyright: ignore[reportMissingImports]
        #  pylint: enable=import-error

        rec = appmap.Recording()
        with rec:
            ExampleClass.wrapped_class_method()
            ExampleClass.wrapped_static_method()
            ExampleClass().wrapped_instance_method()

        assert len(rec.events) == 6

        evt = rec.events[-2]
        assert evt.event == "call"
        assert evt.method_id == "wrapped_instance_method"

    def test_cant_start_twice(self):
        rec = appmap.Recording()
        rec.start()
        with pytest.raises(RuntimeError):
            rec.start()

    def test_can_deepcopy_function(self):
        from copy import deepcopy

        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            modfunc,
        )

        rec = appmap.Recording()
        with rec:
            assert isinstance(modfunc, FunctionWrapper)
            f1 = deepcopy(modfunc)
            f1()

    def test_can_pickle(self, monkeypatch):
        # Make sure subprocesses see whatever config is set for us.
        monkeypatch.setenv("APPMAP_CONFIG", str(Config.current._file))  # pylint: disable=protected-access

        from multiprocessing import Process, Queue

        #  pylint: disable=import-error
        from example_class import modfunc  # pyright: ignore[reportMissingImports]
        #  pylint: enable=import-error

        assert isinstance(modfunc, FunctionWrapper), "modfunc isn't instrumented?"

        q = Queue()
        q.put(modfunc)
        p = Process(target=_call_modfunc, args=(q,))
        p.start()
        p.join()
        assert p.exitcode == 0

    def test_can_copy_function(self):
        import copy as copy_module

        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            modfunc,
        )

        assert copy_module.copy(modfunc) is modfunc
        assert copy_module.deepcopy(modfunc) is modfunc

    def test_can_pickle_method(self):
        import pickle

        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            ExampleClass,
        )

        method = pickle.loads(pickle.dumps(ExampleClass().instance_method))
        rec = appmap.Recording()
        with rec:
            method()
        assert rec.events[0].method_id == "instance_method"

    @pytest.mark.parametrize(
        "get_method",
        [
            pytest.param(lambda c: c.instance_method, id="instance method through class"),
            pytest.param(lambda c: c.static_method, id="static method through class"),
            pytest.param(lambda c: c().static_method, id="static method through instance"),
            pytest.param(lambda c: c.class_method, id="class method"),
        ],
    )
    def test_can_pickle_unbound(self, get_method):
        import pickle

        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            ExampleClass,
        )

        method = get_method(ExampleClass)
        assert pickle.loads(pickle.dumps(method)) == method

    @pytest.mark.parametrize(
        "get_alias",
        [
            pytest.param(lambda m: m.modfunc_alias, id="module function"),
            pytest.param(lambda m: m.Aliases.static_alias, id="static method"),
        ],
    )
    def test_can_pickle_alias(self, get_alias):
        """A function instrumented under another name pickles like the function: by the name it's
        defined with."""
        import pickle

        import example_class  # pyright: ignore[reportMissingImports] pylint: disable=import-error

        alias = get_alias(example_class)
        assert getattr(alias, "_appmap_instrumented", False)
        assert pickle.loads(pickle.dumps(alias))() == "Hello world!"

    def test_deepcopy_rebinds_method(self):
        """Deep-copying an object holding one of its own methods binds the copy's to the copy."""
        import copy as copy_module

        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            ExampleClass,
        )

        obj = ExampleClass()
        obj.callback = obj.return_self
        clone = copy_module.deepcopy(obj)
        assert clone.callback() is clone

        rec = appmap.Recording()
        with rec:
            clone.callback()
        assert rec.events[0].method_id == "return_self"

    def test_protocol_method_through_protocol(self):
        """A method of a protocol that isn't runtime-checkable can be called through the
        protocol."""
        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            Greeter,
            Greeting,
        )

        greeter = Greeter()
        assert Greeting.greeting(greeter) == "Hello"

        rec = appmap.Recording()
        with rec:
            Greeting.greeting(greeter)
        assert rec.events[0].method_id == "greeting"
        assert rec.events[0].receiver["class"] == "example_class.Greeter"

    def test_protocol_method_with_none_receiver(self):
        """Through a protocol, an explicit None receiver is passed as the receiver."""
        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            Greeting,
        )

        rec = appmap.Recording()
        with rec:
            assert Greeting.greeting(None) == "Hello"
            assert Greeting.greet(None, "Bob") == "Hello, Bob"
        greeting, _, greet, _ = rec.events
        assert greeting.receiver["class"] == "builtins.NoneType"
        assert greet.receiver["class"] == "builtins.NoneType"
        assert [(p["name"], p["class"]) for p in greet.parameters] == [("name", "builtins.str")]

    def test_unbound_call_without_receiver(self):
        """Calling an instance method through its class without a receiver fails as it would
        without the agent."""
        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            ExampleClass,
        )

        rec = appmap.Recording()
        with rec, pytest.raises(TypeError, match="missing 1 required positional argument"):
            ExampleClass.return_self()  # pylint: disable=no-value-for-parameter
        call, exception = rec.events
        assert call.receiver is None
        assert exception.event == "return"

    def test_unbound_call_with_only_keywords(self):
        """Calling an instance method through its class with only keyword arguments doesn't record
        one of them as the receiver."""
        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            ExampleClass,
        )

        rec = appmap.Recording()
        with rec, pytest.raises(TypeError, match="missing 1 required positional argument"):
            ExampleClass.instance_with_param(p=1)  # pylint: disable=no-value-for-parameter
        call = rec.events[0]
        assert call.receiver is None
        assert [p["name"] for p in call.parameters] == ["p"]

    def test_weak_class_method(self):
        """A weakref.WeakMethod to an instrumented class method works, and calls through it are
        recorded."""
        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            ExampleClass,
        )

        ref = weakref.WeakMethod(ExampleClass.class_method)
        rec = appmap.Recording()
        with rec:
            assert ref()() == "ClassMethodMixin#class_method, cls ExampleClass"
        assert rec.events[0].method_id == "class_method"

    def test_weak_method(self):
        """A weakref.WeakMethod to an instrumented method works, and calls through it are
        recorded."""
        from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
            ExampleClass,
        )

        obj = ExampleClass()
        ref = weakref.WeakMethod(obj.instance_method)
        rec = appmap.Recording()
        with rec:
            ref()()
        assert rec.events[0].method_id == "instance_method"
        assert rec.events[0].receiver["class"] == "example_class.ExampleClass"

        del obj
        gc.collect()
        assert ref() is None


@pytest.mark.appmap_enabled
@pytest.mark.usefixtures("with_data_dir")
def test_static_cached(events):
    from example_class import (  # pyright: ignore[reportMissingImports] pylint: disable=import-error
        ExampleClass,
    )

    ExampleClass.static_cached(42)
    assert (
        events[0].parameters[0].items()
        >= {"name": "value", "class": "builtins.int", "value": "42"}.items()
    )


class TestRecordingPerThread:
    def test_default_thread(self):
        rec = Recorder.get_current()
        evt = Event({})
        rec.add_event(evt)
        actual = rec.events
        assert len(actual) == 1
        assert actual[0].id == 1

    def test_explicit_thread(self):
        thread_count = 100
        rec_default = Recorder.get_current()

        recorders = {}

        def add_event(name):
            r = ThreadRecorder()
            Recorder.set_current(r)
            r.add_event(Event({"name": name}))
            recorders[name] = r

        threads = [Thread(target=add_event, args=(f"thread{i}",)) for i in range(thread_count)]
        for _, t in enumerate(threads):
            t.start()
        for _, t in enumerate(threads):
            t.join()

        # Each thread should have gotten a recorder
        assert len(recorders) == thread_count

        # All events should show up in the global recorder
        default_events = rec_default.events
        assert len(default_events) == thread_count

        # Each event should be added as the first event to the correct recorder
        for n in range(thread_count):
            events = recorders[f"thread{n}"].events
            assert len(events) == 1
            assert events[0].event["name"] == f"thread{n}"


def test_process_recording(data_dir, shell, tmp_path):
    fixture = data_dir / "package1"
    tmp = tmp_path / "process"
    copytree(fixture, str(tmp / "package1"), dirs_exist_ok=True)
    copy(data_dir / "appmap.yml", str(tmp))
    copytree(data_dir / "flask" / "init", str(tmp / "init"), dirs_exist_ok=True)

    ret = shell.run(
        "python",
        "-m",
        "package1.package2",
        env={"PYTHONPATH": "init", "APPMAP_RECORD_PROCESS": "true"},
        cwd=tmp,
    )
    assert ret.returncode == 0

    appmap_dir = tmp / "tmp" / "appmap" / "process"
    appmap_files = list(appmap_dir.glob("*.appmap.json"))
    assert len(appmap_files) == 1, "this only fails when run from VS Code?"
    actual = json.loads(appmap_files[0].read_text())
    assert len(actual["events"]) > 0
    assert len(actual["classMap"]) > 0


def test_process_recording_filename_is_sanitized(data_dir, shell, tmp_path):
    fixture = data_dir / "package1"
    tmp = tmp_path / "process"
    copytree(fixture, str(tmp / "package1"), dirs_exist_ok=True)
    copy(data_dir / "appmap.yml", str(tmp))
    copytree(data_dir / "flask" / "init", str(tmp / "init"), dirs_exist_ok=True)

    ret = shell.run(
        "python",
        "-m",
        "package1.package2",
        env={"PYTHONPATH": "init", "APPMAP_RECORD_PROCESS": "true"},
        cwd=tmp,
    )
    assert ret.returncode == 0

    appmap_dir = tmp / "tmp" / "appmap" / "process"
    appmap_files = list(appmap_dir.glob("*.appmap.json"))
    assert len(appmap_files) == 1, "this only fails when run from VS Code?"

    filename = appmap_files[0].name
    assert ":" not in filename
