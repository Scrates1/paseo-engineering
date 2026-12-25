---- MODULE Review ----
\* Role-free review state machine: session independence, non-exhausted open,
\* classified risk reason, dual-lens completion, mid-turn pool depletion (C8),
\* and bounded reopen clearing prior approval.
CONSTANTS BrokenIndependent, BrokenExhaustedOpen, BrokenRisk, BrokenDualGate, BrokenReopen
VARIABLES stage, risk, reason, separate, pool, opened_ok, dual, lenses, approved, reopened
vars == <<stage, risk, reason, separate, pool, opened_ok, dual, lenses, approved, reopened>>

Init == /\ stage = 0
        /\ risk \in {"unknown", "ordinary", "high"}
        /\ reason \in BOOLEAN
        /\ separate \in BOOLEAN
        /\ pool \in {"available", "unknown", "exhausted"}
        /\ opened_ok = FALSE
        /\ dual \in BOOLEAN
        /\ lenses = 0
        /\ approved = FALSE
        /\ reopened = FALSE

TypeOK == /\ stage \in {0, 1, 2, 4}
          /\ risk \in {"unknown", "ordinary", "high"}
          /\ reason \in BOOLEAN
          /\ separate \in BOOLEAN
          /\ pool \in {"available", "unknown", "exhausted"}
          /\ opened_ok \in BOOLEAN
          /\ dual \in BOOLEAN
          /\ lenses \in {0, 1, 2}
          /\ approved \in BOOLEAN
          /\ reopened \in BOOLEAN

RiskValid == (risk \in {"ordinary", "high"}) => reason
LensesReady == (~dual /\ lenses = 1) \/ (dual /\ lenses = 2)

IndependentSessions == stage /= 0 => separate
NoExhaustedOpen == stage /= 0 => opened_ok
RiskBound == (stage /= 0 /\ risk \in {"ordinary", "high"}) => reason
DualReviewGate == stage = 4 => (approved /\ LensesReady)
ReopenClearsApproval == stage = 0 => (lenses = 0 /\ ~approved /\ ~opened_ok)

Open == /\ stage = 0
        /\ (separate \/ BrokenIndependent)
        /\ (pool # "exhausted" \/ BrokenExhaustedOpen)
        /\ (RiskValid \/ BrokenRisk)
        /\ stage' = 1
        /\ opened_ok' = (pool # "exhausted")
        /\ lenses' = 1
        /\ approved' = FALSE
        /\ UNCHANGED <<risk, reason, separate, pool, dual, reopened>>

AddLens == /\ stage = 1
           /\ dual
           /\ lenses = 1
           /\ separate
           /\ pool # "exhausted"
           /\ lenses' = 2
           /\ UNCHANGED <<stage, risk, reason, separate, pool, opened_ok, dual, approved, reopened>>

Deplete == /\ stage \in {1, 2}
           /\ pool # "exhausted"
           /\ (~dual \/ lenses = 2)
           /\ pool' = "exhausted"
           /\ UNCHANGED <<stage, risk, reason, separate, opened_ok, dual, lenses, approved, reopened>>

Pass == /\ stage = 1
        /\ LensesReady
        /\ stage' = 2
        /\ approved' = TRUE
        /\ UNCHANGED <<risk, reason, separate, pool, opened_ok, dual, lenses, reopened>>

Reopen == /\ stage \in {1, 2}
          /\ ~reopened
          /\ pool # "exhausted"
          /\ reopened' = TRUE
          /\ stage' = 0
          /\ lenses' = 0
          /\ opened_ok' = FALSE
          /\ approved' = IF BrokenReopen THEN approved ELSE FALSE
          /\ UNCHANGED <<risk, reason, separate, pool, dual>>

Merge == /\ ((stage = 2 /\ approved /\ LensesReady) \/ (BrokenDualGate /\ stage = 1 /\ dual /\ lenses = 1))
         /\ stage' = 4
         /\ UNCHANGED <<risk, reason, separate, pool, opened_ok, dual, lenses, approved, reopened>>

Waiting == stage = 0 /\ (~separate \/ pool = "exhausted" \/ ~RiskValid)
Terminal == (stage = 4 \/ Waiting) /\ UNCHANGED vars

Next == Open \/ AddLens \/ Deplete \/ Pass \/ Reopen \/ Merge \/ Terminal
Spec == Init /\ [][Next]_vars
LiveSpec == Spec /\ WF_vars(Next)
EligibleCompletes == (stage = 1) ~> (stage = 4)
====
