---- MODULE Review ----
\* A single production head, for either remaining family. A successful observation
\* is tied to the current dispatch. After recovery a new independent review is needed.
CONSTANTS BrokenRisk, BrokenEvidence, BrokenIdentity, BrokenRenewal, BrokenApproval
VARIABLES stage, risk, separate, proof, same, recovered, disclosed
vars == <<stage, risk, separate, proof, same, recovered, disclosed>>
Init == /\ stage = 0 /\ risk \in {"unknown", "ordinary", "high"} /\ separate \in BOOLEAN
        /\ proof \in BOOLEAN /\ same \in BOOLEAN /\ recovered = FALSE /\ disclosed \in BOOLEAN
TypeOK == /\ stage \in {0,1,2,3,4} /\ risk \in {"unknown", "ordinary", "high"} /\ separate \in BOOLEAN
          /\ proof \in BOOLEAN /\ same \in BOOLEAN /\ recovered \in BOOLEAN /\ disclosed \in BOOLEAN
Classified == risk \in {"ordinary", "high"}
RiskBound == stage /= 0 /\ same => Classified
FreshEvidence == stage /= 0 /\ same => proof /\ disclosed
Independent == stage /= 0 => separate
Rechecked == stage = 4 /\ same => ~recovered
Approved == stage /= 3

Open == /\ stage = 0 /\ (separate \/ BrokenIdentity)
        /\ (~same \/ ((Classified \/ BrokenRisk) /\ ((proof /\ disclosed) \/ BrokenEvidence) /\ ~recovered))
        /\ stage' = 1 /\ UNCHANGED <<risk, separate, proof, same, recovered, disclosed>>
Pass == /\ stage = 1 /\ (~same \/ ~recovered)
        /\ stage' = 2 /\ UNCHANGED <<risk, separate, proof, same, recovered, disclosed>>
Recover == /\ same /\ ~recovered /\ stage \in {1,2}
           /\ recovered' = TRUE /\ UNCHANGED <<stage, risk, separate, proof, same, disclosed>>
Reopen == /\ recovered /\ same /\ stage \in {1,2}
          /\ same' = FALSE /\ stage' = 0 /\ UNCHANGED <<risk, separate, proof, recovered, disclosed>>
Merge == /\ (stage = 2 \/ (stage = 1 /\ BrokenApproval)) /\ (~same \/ ~recovered \/ BrokenRenewal)
         /\ stage' = IF stage = 2 THEN 4 ELSE 3
         /\ UNCHANGED <<risk, separate, proof, same, recovered, disclosed>>
Waiting == stage = 0 /\ (~separate \/ (same /\ (~Classified \/ ~proof \/ ~disclosed)))
Next == Open \/ Pass \/ Recover \/ Reopen \/ Merge \/ ((Waiting \/ stage = 4) /\ UNCHANGED vars)
Spec == Init /\ [][Next]_vars
LiveSpec == Spec /\ WF_vars(Next)
EligibleCompletes == (stage = 1) ~> (stage = 4)
====
