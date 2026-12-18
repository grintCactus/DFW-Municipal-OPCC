"""Same-Item Matching: the earlier city lines that are the same item as a new line.

A line is its normalised wording, its unit and its bid date. Only lettings dated before the bid date count.

  1. An allowance or a lump sum is not matched (support/ignore_rule.py): a person prices it.
  2. The Candidate Search (candidate_search.py) takes 40 earlier wordings of the same unit.
  3. A wording that no city has bid before is read by the Same-Item Judge (same_item_judge.py), a language model. What it marks
     as the same item counts where the Attribute Check (attribute_check.py) agrees.
  4. A wording that a city has bid before is its own first reference. When the references come from fewer than five earlier
     projects, the Judge reads the candidates as well.
  5. The Same-Item Graph (same_item_graph.py) brings in what is tied to these, except to a vague one (vague_item_rule.py).

No reference means that the line is not covered, and a person prices it: there is no forced price and no price of a similar kind of
item. What the model finds for a line is used for that line only and is never written into the library.

  matching.line(wording, unit, date, description)   a Line
  matching.prepare(lines, progress)                 has the model read what it has not read yet (some seconds for a schedule)
  matching.find(line)                               Found(state, wordings, reason), at once; "unread" until prepare() has run
  matching.bids(line, found)                        [(wording, Bid)], the earlier prices (support/city_history.py)
  matching.waiting(lines), matching.step(lines)     the same as prepare(), one round of questions at a time
  matching.opening(answers)                         the same matching with answers of its own: one opening of the page
"""
import collections
import copy
import threading

from . import candidate_search, same_item_judge
from .attribute_check import agrees, parse, stated
from .attribute_check import question as attribute_question
from .support.ignore_rule import ignored
from .same_item_graph import references

FEW = 5                               # projects: below this the Judge also reads a wording that was bid before
LONGEST = same_item_judge.LONGEST
NEAREST = 2000                        # labelled wordings looked through for the nearest one

Line = collections.namedtuple("Line", "wording unit date text")
# state: "found", "none" (no reference), "ignored" (reason: allowance or lump sum), "unread" (the model has to read it first). wordings: [(wording, "own" | "start" | "linked")]. complete: False when a reading that could add more is still open.
Found = collections.namedtuple("Found", "state wordings reason complete")


class SameItemMatching:
    def __init__(self, library, history, vectors, model=None, answers=None):
        """All from support/: library.Library, city_history.CityHistory, meaning.Vectors, deepseek.DeepSeek (or None) and
        deepseek.Answers (what the model has read so far)."""
        self.library, self.history, self.vectors, self.model = library, history, vectors, model
        self.answers = answers if answers is not None else {}
        self._units, self._labels, self._lists, self._found, self._lock = {}, {}, {}, {}, threading.RLock()

    # ---- the line --------------------------------------------------------------------------------------------------
    def line(self, wording, unit, date, description=""):
        """description: the line as written. A wording that the library has is read by its public text."""
        text = self.library.printed(wording) or " ".join(str(description or wording).split())[:LONGEST]
        return Line(wording, unit or "", date, text)

    def _stated(self, line):
        """What the line states, or None when the model has not listed its attributes yet."""
        attributes = self.library.attributes(line.wording)
        if attributes is None:
            reply = self.answers.get(("attributes", self._attribute_question(line)))
            if reply is None:
                return None
            attributes = parse(reply)
        return stated("%s \x1f %s" % (line.text, line.wording), attributes)

    def _stated_public(self, wording):
        return stated("%s \x1f %s" % (self.library.printed(wording), wording), self.library.attributes(wording))

    def _attribute_question(self, line):
        return attribute_question(line.text, self.library.item(line.wording))

    def _judge_question(self, line, candidates):
        text, item = self.library.text, self.library.item
        return same_item_judge.question(line.text, line.unit, item(line.wording), [(text(w), item(w)) for w in candidates])

    def _own_label(self, wording):
        """The label of a wording that has none: the action and the item of the nearest labelled one, without its size."""
        if self.library.label(wording) is not None:
            return None
        if wording not in self._labels:
            near = self.vectors.nearest(wording, lambda w: self.library.label(w) is not None, NEAREST)
            act, item, _ = self.library.label(near) if near else candidate_search.NO_LABEL
            self._labels[wording] = (act, item, "")
        return self._labels[wording]

    # ---- the Candidate Search --------------------------------------------------------------------------------------
    def _earlier(self, line):
        """Every wording of the unit that a city has bid before the date, by likeness of meaning. Allowances and lump sums are
        left out here, once for every later step."""
        if line.unit not in self._units:
            self._units[line.unit] = self.vectors.of([w for w in self.history.wordings(line.unit)
                                                      if not ignored(self.library.text(w), line.unit)],
                                                     lambda w: self.history.first_date(w, line.unit))
        return self._units[line.unit].like(line.wording, line.date)

    def _candidates(self, line, earlier):
        return candidate_search.candidates(line.wording, earlier, self.library.label, self._own_label(line.wording))

    def _listed(self, line):
        """(a city has bid this wording before, the candidates with the wording itself first, the candidates without it)"""
        if line not in self._lists:
            earlier = self._earlier(line)
            own = line.wording in earlier
            first = self._candidates(line, earlier) if earlier else []
            if own:
                others = self._candidates(line, [w for w in earlier if w != line.wording])
                first = [line.wording, *(w for w in first if w != line.wording)]
            self._lists[line] = own, first, others if own else first
        return self._lists[line]

    # ---- the steps -------------------------------------------------------------------------------------------------
    def _judged(self, line, candidates, same, open_):
        """The candidates that the Judge marks as the same item and the Attribute Check agrees with (same), or None when the Judge
        has not read the list yet (its question goes to open_)."""
        question = self._judge_question(line, candidates)
        reply = self.answers.get(("judge", question))
        if reply is None:
            open_.append(("judge", question))
            return None
        marks = same_item_judge.marks(reply, [self.library.text(w) for w in candidates])
        return [w for i, w in enumerate(candidates, 1) if marks.get(i) == "S" and same(w)]

    def _work(self, line):
        """(Found with what has been read so far, the questions that are still open)"""
        why = ignored(line.text, line.unit)
        if why:
            return Found("ignored", [], why, True), []
        own, listed, others = self._listed(line) if line.wording else (False, [], [])
        if not listed:
            return Found("none", [], "", True), []
        open_, mine = [], self._stated(line)
        if mine is None:
            open_.append(("attributes", self._attribute_question(line)))
        same = lambda w: agrees(mine, self._stated_public(w))
        text = self.library.text
        use = lambda starts, listed: references(line.text, line.unit, starts, listed, self.library.graph, same, text)
        if own:
            found = [(w, "own" if w == line.wording else how) for w, how in use([line.wording], listed)]
            if self.projects(line, found) >= FEW:
                return Found("found", found, "", not open_), open_
            starts = self._judged(line, others, same, open_) if others else []
            if starts is None or mine is None:
                return Found("found", found, "", False), open_
            found = [(w, "own" if w == line.wording else how)
                     for w, how in use([line.wording, *starts], [line.wording, *others])]
            return Found("found", found, "", True), []
        starts = self._judged(line, listed, same, open_)
        if starts is None or mine is None:
            return Found("unread", [], "", False), open_
        found = use(starts, listed)
        return Found("found" if found else "none", found, "", True), []

    # ---- what the program calls ------------------------------------------------------------------------------------
    def opening(self, answers):
        """This matching for one opening of the page (web/city_engine.py): it starts from these answers, an empty
        deepseek.Answers, with nothing found, and keeps what the model reads for it to itself. The library, the bids, the vectors,
        the model and the candidate lists are shared: none of them depends on what the model has answered."""
        other = copy.copy(self)
        other.answers, other._found = answers, {}
        return other

    def find(self, line):
        with self._lock:
            hit = self._found.get(line)
            if hit is None:
                hit, open_ = self._work(line)
                if not open_:
                    self._found[line] = hit
            return hit

    def open_questions(self, line):
        """What the model still has to read for this line: [(kind, question)]."""
        with self._lock:
            return [] if line in self._found else self._work(line)[1]

    def waiting(self, lines):
        """The lines that the model still has to read."""
        return [x for x in dict.fromkeys(lines) if self.open_questions(x)]

    def can_read(self):
        return self.model is not None and self.model.available()

    def step(self, lines):
        """Puts every open question of these lines to the model at once and keeps each reply as it comes in. False when none is open."""
        open_ = list(dict.fromkeys(q for x in dict.fromkeys(lines) for q in self.open_questions(x)))
        for question, reply in self.model.ask(open_) if open_ else ():
            self.answers.update({question: reply})
        return bool(open_)

    def prepare(self, lines, progress=None):
        """Has the model read everything that is open for these lines. progress(lines ready, lines) is called after every round of
        questions. Returns the lines that could not be read (there is no model to ask)."""
        lines = list(dict.fromkeys(lines))
        while True:
            waiting = self.waiting(lines)
            if progress:
                progress(len(lines) - len(waiting), len(lines))
            if not waiting or not self.can_read():
                return waiting
            self.step(waiting)

    def bids(self, line, wordings):
        """[(wording, Bid)]: every earlier city price of these wordings. wordings: Found.wordings."""
        return [(w, b) for w, _ in wordings for b in self.history.before(w, line.unit, line.date)]

    def projects(self, line, wordings):
        return len({b.project for _, b in self.bids(line, wordings)})
