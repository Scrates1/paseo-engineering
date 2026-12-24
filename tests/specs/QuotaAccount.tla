---- MODULE QuotaAccount ----
\* One binding A.weekly and an unrelated account B with a different pool set.
\* A complete newer report is eventually delivered after the round trip.
CONSTANTS BrokenReturn, BrokenProjection, BrokenAuthorization
VARIABLES phase, saved, status, visible, proof
vars == <<phase, saved, status, visible, proof>>
Init == /\ phase = "A" /\ saved = FALSE /\ status = "exhausted"
        /\ visible = status /\ proof = FALSE
TypeOK == /\ phase \in {"A","B","checked","back","done"} /\ saved \in BOOLEAN
          /\ status \in {"unknown","exhausted","available"} /\ proof \in BOOLEAN
          /\ visible \in {"unknown","exhausted","available"}
SameView == visible = status
AccountScoped == IF phase \in {"B","checked"} THEN saved /\ status /= "exhausted"
                 ELSE ~saved /\ (phase = "done" \/ status = "exhausted")
CompleteOnly == proof => phase \in {"checked","done"}
Duplicate == /\ phase \in {"A","back"} /\ UNCHANGED <<phase,saved,status,proof>>
             /\ visible' = IF BrokenProjection THEN "unknown" ELSE status
Switch == /\ phase = "A" /\ phase' = "B" /\ saved' = TRUE
          /\ status' = "unknown" /\ visible' = status' /\ proof' = FALSE
CheckOther == /\ phase = "B" /\ phase' = "checked" /\ saved' = TRUE
              /\ status' = "available" /\ visible' = status' /\ proof' = TRUE
ReturnPartial == /\ phase \in {"B","checked"} /\ phase' = "back" /\ saved' = FALSE
                 /\ status' = IF BrokenReturn THEN "available" ELSE "exhausted"
                 /\ visible' = status' /\ proof' = FALSE
RotateLogin == /\ phase = "back" /\ UNCHANGED <<phase,saved,status,visible>>
               /\ proof' = BrokenAuthorization
Recover == /\ phase = "back" /\ phase' = "done" /\ saved' = FALSE
           /\ status' = "available" /\ visible' = status' /\ proof' = TRUE
Next == Switch \/ CheckOther \/ Duplicate \/ ReturnPartial \/ RotateLogin \/ Recover
        \/ (phase = "done" /\ UNCHANGED vars)
Spec == Init /\ [][Next]_vars
LiveSpec == Spec /\ WF_vars(Switch) /\ WF_vars(ReturnPartial) /\ WF_vars(Recover)
EventuallyRecovered == (phase = "A") ~> (phase = "done")
====
