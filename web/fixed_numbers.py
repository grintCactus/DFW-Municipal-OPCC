"""Numbers that the program does not work out from the city bids it holds. They stand as they were on 2026-12-16.

Until that day the public lettings of cities and of TxDOT were read together, and these numbers rested on both, or on the way in
which a city line was priced before Same-Item Matching. The program now reads city lettings only. The owner kept the numbers as
they stood, so no city price moved. They are the same for every bid date, a past one too. Nothing in this repository computes
them any more: how they were computed is in the commit before this file (c9dfb9e), web/estimate_low_bid.py.
"""

# The competition discount: what the awarded bid comes to, as a share of the middle bid, by the number of bidders.
#   f             the median, over the public lettings with that many bidders, of (the awarded bidder's total / the median of the
#                 bidders' totals), cities and TxDOT together, at least ten lettings; times one factor for cities: the median, over
#                 the city lettings, of their own ratio / the joint one
#   p25, p75      the quartiles of the same ratios, times the same factor
#   lettings      how many lettings stand behind the number
# Every total is that of the unit-priced lines alone: no lump sums, no allowances, no pumps, buildings and the like.
DISCOUNT = {
    3: {"f": 0.8872352474490347, "p25": 0.803541354007325, "p75": 0.9433205008091421, "lettings": 517},
    4: {"f": 0.8620255941687613, "p25": 0.785207820415567, "p75": 0.913602120148401, "lettings": 493},
    5: {"f": 0.8516902186189016, "p25": 0.772103636231272, "p75": 0.9092791830463518, "lettings": 367},
    6: {"f": 0.8317370219683787, "p25": 0.7573416922530709, "p75": 0.8854941902063534, "lettings": 289},
    7: {"f": 0.8399417898654209, "p25": 0.7577990835951341, "p75": 0.8962264701757593, "lettings": 214},
    8: {"f": 0.8296431428753285, "p25": 0.7789759102078124, "p75": 0.8761857394434077, "lettings": 133},
    9: {"f": 0.8414815962493798, "p25": 0.7691005251751744, "p75": 0.8844141861138012, "lettings": 103},
    10: {"f": 0.817663361446241, "p25": 0.7712838292858578, "p75": 0.86447417775652, "lettings": 54},
    11: {"f": 0.8101478351745355, "p25": 0.6885955532267928, "p75": 0.8755904592059477, "lettings": 34},
    12: {"f": 0.7887986346332783, "p25": 0.7348130533597937, "p75": 0.8367956966335165, "lettings": 26},
    13: {"f": 0.853988538393465, "p25": 0.7854965129185987, "p75": 0.8757386275352663, "lettings": 14},
    14: {"f": 0.8219497855450683, "p25": 0.7011064231695643, "p75": 0.8736980872622668, "lettings": 10}}

# The price level of each year for bids of 2020, the year before the cities' own index begins (estimate_low_bid.Index): the factor
# from 2020 to a year is its level / the level of 2020. It is the chain of the median yearly price changes of the items that were
# bid in both years, cities and TxDOT together, 2016 = 100. After the last year here the cities' own index carries on.
EARLY_YEAR = 2020
EARLY_LEVELS = {
    2020: 106.65835779021761,
    2021: 106.65835779021761,
    2022: 131.64881789372032,
    2023: 144.81369968309235,
    2024: 160.26229752031813,
    2025: 160.26229752031813,
    2026: 137.72541193152338}

# P70, P80 and the ranges around P50: quantiles of (the estimate / the awarded bid) over n = 430 city lettings from 2020-02-14 to
# 2026-11-06, each estimated from the lettings before it, as city lines were priced before Same-Item Matching.
#   P70 = P50 / p30               p30 over the p70_n = 174 lettings of the last two years
#   P80 = P50 / p_not_under       the quantile not_under_level: 17.5% of the lettings were awarded above their P80 (the limit is 20%)
#   half of the lettings          P50 / p75 to P50 / p25
#   80% of the lettings           P50 / p90 to P50 / p10
CALIBRATION = {
    "n": 430, "p70_n": 174, "p10": 0.702831, "p25": 0.837855, "p30": 0.895516, "p75": 1.187692, "p90": 1.471425,
    "p_not_under": 0.768528, "not_under_level": 0.1752}
