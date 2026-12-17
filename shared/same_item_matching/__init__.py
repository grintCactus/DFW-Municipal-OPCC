"""Same-Item Matching: the earlier public city bids that are the same item as a new line. Five steps, one file each:

  1  candidate_search.py    Candidate Search: the 40 earlier wordings most like the line
  2  same_item_judge.py     Same-Item Judge: DeepSeek marks each of them (same item, very alike, related, not the same)
  3  attribute_check.py     Attribute Check: a mark counts only when nothing that both texts state differs (size, material, work ...)
  4  same_item_graph.py     Same-Item Graph: what a review tied to a reference comes in with it
  5  vague_item_rule.py     Vague-Item Rule: a reference that says too little of the line is used alone

matching.py runs them in this order for a line's wording, unit and bid date. support/ holds what they need: the rule for lines that
are not matched at all, the uniform spelling, the library, the cities' earlier bids and the calls to the models.

The price of a line from its references is in web/city_line_price.py, the order of the references on the page in
web/city_reference_list.py.
"""
