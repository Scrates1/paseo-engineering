---- MODULE Risk ----
\* One isolated production slice. A revision invalidates the previous signature.
CONSTANTS BrokenAuthor, BrokenReview, BrokenFloor, BrokenSeal, BrokenVersion
VARIABLES stage, level, primary, separate, revised, current
vars == <<stage, level, primary, separate, revised, current>>
Init == /\ stage = "ISOLATED" /\ level = "L2"
        /\ primary = FALSE /\ separate = FALSE /\ revised = FALSE /\ current = FALSE
TypeOK == /\ stage \in {"ISOLATED","IMPLEMENTING","IN_REVIEW","REVIEW_PASSED",
                        "INTEGRATED","COMPLETED","DELIVERY_BLOCKED","SUPERSEDED"}
          /\ level \in {"L2","L3"} /\ primary \in BOOLEAN /\ separate \in BOOLEAN
          /\ revised \in BOOLEAN /\ current \in BOOLEAN
BoundAuthor == stage /= "ISOLATED" => primary
Independent == stage \in {"IN_REVIEW","REVIEW_PASSED","INTEGRATED","COMPLETED"} => separate
Protected == level = "L3" => stage \in {"SUPERSEDED","DELIVERY_BLOCKED"}
Signed == stage \in {"INTEGRATED","COMPLETED"} => current
Bind == /\ stage = "ISOLATED" /\ stage' = "IMPLEMENTING"
        /\ primary' \in BOOLEAN /\ (primary' \/ BrokenAuthor)
        /\ UNCHANGED <<level, separate, revised, current>>
Open == /\ stage = "IMPLEMENTING" /\ stage' = "IN_REVIEW"
        /\ separate' \in BOOLEAN /\ (separate' \/ BrokenReview)
        /\ UNCHANGED <<level, primary, revised, current>>
Approve == /\ stage = "IN_REVIEW" /\ stage' = "REVIEW_PASSED" /\ current' = TRUE
           /\ UNCHANGED <<level, primary, separate, revised>>
Revise == /\ stage = "REVIEW_PASSED" /\ ~revised /\ revised' = TRUE
          /\ current' = FALSE /\ separate' = FALSE /\ stage' = "IMPLEMENTING"
          /\ UNCHANGED <<level, primary>>
Merge == /\ (stage = "REVIEW_PASSED" \/ (BrokenVersion /\ revised /\ stage = "IN_REVIEW"))
         /\ stage' = "INTEGRATED" /\ UNCHANGED <<level, primary, separate, revised, current>>
Escalate == /\ stage \in {"IMPLEMENTING","IN_REVIEW","REVIEW_PASSED"}
            /\ level' = "L3" /\ stage' = IF BrokenFloor THEN stage ELSE "SUPERSEDED"
            /\ UNCHANGED <<primary, separate, revised, current>>
Seal == /\ stage = "INTEGRATED" /\ level' = "L3" /\ stage' = "DELIVERY_BLOCKED"
        /\ UNCHANGED <<primary, separate, revised, current>>
Verify == /\ (stage = "INTEGRATED" \/ (BrokenSeal /\ stage = "DELIVERY_BLOCKED"))
          /\ stage' = "COMPLETED" /\ UNCHANGED <<level, primary, separate, revised, current>>
Done == stage \in {"COMPLETED","DELIVERY_BLOCKED","SUPERSEDED"}
Next == Bind \/ Open \/ Approve \/ Revise \/ Merge \/ Escalate \/ Seal \/ Verify \/ (Done /\ UNCHANGED vars)
Spec == Init /\ [][Next]_vars
LiveSpec == Spec /\ WF_vars(Next)
ReviewResolves == (stage = "IN_REVIEW") ~> Done
====
