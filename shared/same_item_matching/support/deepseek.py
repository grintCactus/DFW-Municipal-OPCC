"""Asks DeepSeek the two questions of Same-Item Matching.

  judge        one new line with its candidates (same_item_judge_prompt.txt)
  attributes   one wording's attributes (attribute_check_prompt.txt)

The model is DeepSeek V4.1 Flash, answering directly, without thinking. Every question is a request of its own, many at once; a
reply takes one to three seconds. What is sent is the description and the unit of a line and the public wordings it is compared
with: no quantity, no price, no name of a project or a file.
The key is the owner's: DEEPSEEK_API_KEY, the file that DEEPSEEK_API_KEY_FILE names (the server) or, where neither is set, the
Keychain of this Mac (service "deepseek-api-key"). It goes into the header of a request and nowhere else.
Answers holds the replies by the MD5 of the model with its prompt and of the question. The page keeps them for one opening only, in
memory (web/city_engine.py; the owner's decision of 2026-12-17): a line is not sent twice while the page stays open, and a page that
is opened again asks again. The known-answer checks and the back-test read stored answers from a file.
DEEPSEEK_URL can send the questions to a stand-in on this computer instead, as the package check does: an address on 127.0.0.1 or
localhost, nothing else.
"""
import functools
import hashlib
import json
import os
import random
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed

import local_config
from .. import attribute_check, same_item_judge

URL, MODEL, KEYCHAIN = "https://api.deepseek.com/chat/completions", "deepseek-flash", "deepseek-api-key"
#: kind of question: (what is sent before it, temperature, longest reply in tokens), as in the tests (docs/METHOD.md, section 2.25)
KINDS = {"judge": (same_item_judge.prompt()[0], 0.1, 4000), "attributes": (attribute_check.prompt(), 0, 220)}
AT_ONCE, TRIES, TIMEOUT = 100, 4, 30              # requests at once, tries for a question, seconds without a sign of the server
STAND_IN = re.compile(r"http://(127\.0\.0\.1|localhost):\d+/")    # the only addresses that DEEPSEEK_URL may give


class ModelError(RuntimeError):
    """DeepSeek gave no answer. The text says why, in words for the page."""


def _md5(text):
    return hashlib.md5(text.encode()).hexdigest()


class Answers:
    """(kind, question) -> the model's reply, in memory. path: a file that they are read from and that a new reply is added to."""

    def __init__(self, path=None):
        self.path, self._replies = path, {}
        self._prompt = {kind: _md5(MODEL + "\n" + before) for kind, (before, _, _) in KINDS.items()}
        if path and os.path.exists(path):
            self.read(path)

    def read(self, path):
        """Takes the answers of this file. An answer that is here already stays."""
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:                 # a line that was cut off when the program ended
                    continue
                if r["prompt"] == self._prompt.get(r["kind"]):
                    self._replies.setdefault((r["kind"], r["question"]), r["reply"])

    def __len__(self):
        return len(self._replies)

    def get(self, key, default=None):
        return self._replies.get((key[0], _md5(key[1])), default)

    def update(self, replies):
        """replies: {(kind, question): reply}"""
        rows = [{"kind": k, "prompt": self._prompt[k], "question": _md5(q), "reply": r} for (k, q), r in replies.items()]
        self._replies.update({(r["kind"], r["question"]): r["reply"] for r in rows})
        if self.path:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


class DeepSeek:
    @functools.cached_property
    def _address(self):
        url = os.environ.get("DEEPSEEK_URL", "")
        return url if STAND_IN.match(url) else URL

    @functools.cached_property
    def _key(self):
        key = local_config.secret("DEEPSEEK_API_KEY")
        if key is None and sys.platform == "darwin":
            key = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN, "-w"], capture_output=True, text=True).stdout
        return (key or "").strip()

    @functools.cached_property
    def _certificates(self):
        context = ssl.create_default_context()
        if os.path.exists("/etc/ssl/cert.pem"):    # a python.org build of macOS brings none of its own
            context.load_verify_locations("/etc/ssl/cert.pem")
        return context

    def available(self):
        """There is a key on this computer."""
        return bool(self._key)

    def ask(self, questions):
        """questions: [(kind, question)]. Yields (question of the list, reply) as the replies come in. When one fails, those that
        were not sent yet are left out and the ModelError comes last."""
        failed = None
        with ThreadPoolExecutor(min(AT_ONCE, len(questions))) as pool:
            jobs = {pool.submit(self._reply, *q): q for q in questions}
            for job in as_completed(jobs):
                try:
                    reply = job.result()
                except CancelledError:
                    continue
                except ModelError as e:
                    failed = failed or e
                    for other in jobs:
                        other.cancel()
                    continue
                yield jobs[job], reply
        if failed:
            raise failed

    def _reply(self, kind, question):
        before, temperature, longest = KINDS[kind]
        body = json.dumps({"model": MODEL, "thinking": {"type": "disabled"}, "temperature": temperature, "max_tokens": longest,
                           "messages": [{"role": "system", "content": before}, {"role": "user", "content": question}]}).encode()
        for wait in range(TRIES):
            if wait:
                time.sleep(2 ** (wait - 1) * (0.5 + random.random()))
            request = urllib.request.Request(self._address, body, {"Content-Type": "application/json"})
            request.add_unredirected_header("Authorization", "Bearer " + self._key)
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT, context=self._certificates) as r:
                    choice = json.load(r)["choices"][0]
                if choice["finish_reason"] == "stop" and choice["message"]["content"].strip():
                    return choice["message"]["content"].strip()
            except urllib.error.HTTPError as e:
                if e.code < 500 and e.code != 429:             # trying again would not help
                    raise ModelError({401: "DeepSeek does not accept the key of this computer", 402: "The DeepSeek balance is used up"}
                                     .get(e.code, "DeepSeek rejected the question (%d)" % e.code)) from None
            except (OSError, ValueError, LookupError):
                pass
        raise ModelError("DeepSeek gives no answer. Check the internet connection")
