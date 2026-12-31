-- Independent specification of the S4 two-bit membership transition.
def commit (mask bit : BitVec 2) := mask ||| bit

theorem repeatCommit (mask bit : BitVec 2) :
    commit (commit mask bit) bit = commit mask bit := by decide +revert

theorem keepOther (mask bit : BitVec 2) :
    (commit mask bit &&& ~~~bit) = (mask &&& ~~~bit) := by decide +revert

theorem included (mask bit : BitVec 2) :
    (commit mask bit &&& bit) = bit := by decide +revert
