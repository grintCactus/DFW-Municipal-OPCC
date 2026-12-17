"""The local language model of this computer, for the data work: loading, generating, and never two at once.

The model is Qwen4-35B-A3B in 4 bits, run with mlx-vlm in its own environment (tools/llm-venv, not versioned). Nothing that it
reads leaves the computer. It takes about 31 GB of memory, so two programs must not hold it together:
  - whoever loads it holds tools/local_llm.lock until it unloads;
  - a program that a person is waiting for (first=True) also holds tools/local_llm.wanted from before it loads until it ends.
    A long job looks at that file before every group of prompts, unloads, waits until it is free and loads again.
Both are file locks of the system: they go when the program ends, however it ends.
A long job runs only while the computer has memory to spare: it loads the model when FREE_GB are free, and gives it up as soon
as the system reports that memory is short.

  tools/llm-venv/bin/python -B data_intake/local_llm.py serve
      The worker of build_same_item_library.py --read: reads one JSON object for each line of its input,
      {"system": ..., "users": [...], "max_tokens": n}, and writes {"replies": [...]}; {"ready": seconds} comes first.
"""
import fcntl
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON = os.path.join(ROOT, "tools", "llm-venv", "bin", "python")
REPO = "lmstudio-community/Qwen4-35B-A3B-MLX-4bit"
REVISION = "6a3a6ed7b4200b658fb10b690d869272e93cb598"
LOCK, WANTED = (os.path.join(ROOT, "tools", n) for n in ("local_llm.lock", "local_llm.wanted"))
FREE_GB = 35            # what must be free before a long job loads the model: the model and some room beside it
MINUTES = 3             # ... and for how long in a row, so that the model does not go in and out


def installed():
    """The environment and the model's files are on this computer."""
    hub = os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface"), "hub")
    return os.path.exists(PYTHON) and os.path.isdir(
        os.path.join(hub, "models--" + REPO.replace("/", "--"), "snapshots", REVISION))


def memory():
    """(the system says that memory is short, GB free). (False, None) where the system does not say (it is not macOS)."""
    try:
        level, free, size = subprocess.run(
            ["sysctl", "-n", "kern.memorystatus_vm_pressure_level", "kern.memorystatus_level", "hw.memsize"],
            capture_output=True, text=True, timeout=10).stdout.split()
        return int(level) > 1, int(free) / 100 * int(size) / 2 ** 30
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, None


class _FileLock:
    def __init__(self, path):
        self.path, self.file = path, None

    def take(self, how, wait=True):
        """how: fcntl.LOCK_EX or LOCK_SH. False when it is taken and wait is False."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        f = open(self.path, "a")
        try:
            fcntl.flock(f, how | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            f.close()
            return False
        self.file = f
        return True

    def free(self):
        if self.file:
            self.file.close()                          # closing the file gives the lock back
            self.file = None


class Model:
    """The loaded model. first=True: a person is waiting, so a long job has to give the model up."""

    def __init__(self, first=False, lock=LOCK, wanted=WANTED):
        self.first, self._lock, self._wanted = first, _FileLock(lock), _FileLock(wanted)
        if first:
            self._wanted.take(fcntl.LOCK_SH)
        else:
            self._wait(1)
        self.load()

    def load(self):
        self._lock.take(fcntl.LOCK_EX)
        import importlib
        from huggingface_hub import snapshot_download
        from mlx_vlm import load
        ar = importlib.import_module("mlx_vlm.generate.ar")    # the package name is shadowed by generate()
        self.model, self.processor = load(snapshot_download(REPO, revision=REVISION))
        self.tok = getattr(self.processor, "tokenizer", self.processor)
        # batch_generate formats each prompt again with the default template (thinking on); the prompts here are formatted
        # already, with thinking off, so they are passed through.
        ar.apply_chat_template = lambda processor, config, prompt, **kw: prompt

    def unload(self):
        import gc
        import mlx.core as mx
        self.model = self.processor = self.tok = None
        gc.collect()
        mx.clear_cache()
        self._lock.free()

    def close(self):
        self.unload()
        self._wanted.free()

    def _person_waits(self, wait=False):
        """A person is waiting for the model. wait=True: comes back when nobody is any more."""
        probe = _FileLock(self._wanted.path)
        if probe.take(fcntl.LOCK_EX, wait):
            probe.free()
            return False
        return True

    def _wait(self, minutes):
        """Until no person waits for the model and FREE_GB are free, looked at once a minute, `minutes` times in a row."""
        good, told = 0, False
        while True:
            self._person_waits(wait=True)
            short, free = memory()
            good = good + 1 if free is None or (free >= FREE_GB and not short) else 0
            if good >= minutes:
                return
            if not good and not told:
                print("waiting for memory: %.0f GB free, %d GB needed" % (free, FREE_GB), file=sys.stderr, flush=True)
                told = True
            time.sleep(60)

    def give_way(self):
        """For a long job, before every group of prompts: gives the model up while a person is waiting for it or while memory
        is short, and loads it again afterwards."""
        if self.first:
            return False
        person = self._person_waits()
        if not person and not memory()[0]:
            return False
        self.unload()
        self._wait(1 if person else MINUTES)
        self.load()
        return True

    def prompt(self, system, user, effort="off"):
        kw = {"enable_thinking": False} if effort == "off" else {"reasoning_effort": effort}
        return self.tok.apply_chat_template([{"role": "system", "content": system}, {"role": "user", "content": user}],
                                            tokenize=False, add_generation_prompt=True, **kw)

    def generate(self, system, users, max_tokens, effort="off"):
        """Greedy replies for several prompts at once: (texts, prompt tokens, reply tokens)."""
        from mlx_vlm import batch_generate, generate
        self.give_way()
        prompts = [self.prompt(system, u, effort) for u in users]
        if len(prompts) == 1:
            res = generate(self.model, self.processor, prompts[0], max_tokens=max_tokens, temperature=0.0, verbose=False)
            return [res.text], int(res.prompt_tokens), int(res.generation_tokens)
        # No sampler given: the batch generator decodes greedily (argmax), as temperature 0 does above.
        res = batch_generate(self.model, self.processor, prompts=prompts, max_tokens=max_tokens, verbose=False)
        return list(res.texts), int(res.stats.prompt_tokens), int(res.stats.generation_tokens)


def serve():
    os.environ["HF_HUB_OFFLINE"] = "1"                 # the model's files are here; nothing is asked of the network
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")  # the answers' own channel: libraries may print to the old one
    os.dup2(2, 1)

    def say(x):
        out.write(json.dumps(x, ensure_ascii=False) + "\n")
        out.flush()
    t0 = time.time()
    model = Model(first=True)
    say({"ready": round(time.time() - t0, 1)})
    for line in sys.stdin:
        r = json.loads(line)
        try:
            say({"replies": model.generate(r["system"], r["users"], r["max_tokens"])[0]})
        except Exception as e:                         # the caller decides what to do about it
            say({"error": "%s: %s" % (type(e).__name__, e)})


if __name__ == "__main__":
    if sys.argv[1:] != ["serve"]:
        sys.exit(__doc__)
    serve()
