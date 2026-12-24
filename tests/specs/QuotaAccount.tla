---- MODULE QuotaAccount ----
\* One binding A.weekly and an unrelated account B with a different pool set.
\* A complete newer report is eventually delivered after the round trip.
CONSTANTS BrokenReturn, BrokenProjection, BrokenAuthorization, BrokenMixed, BrokenNeutral
VARIABLES phase, saved, status, visible, proof
vars == <<phase, saved, status, visible, proof>>
Init == /\ phase = "A" /\ saved = FALSE /\ status = "exhausted"
        /\ visible = status /\ proof = FALSE
TypeOK == /\ phase \in {"A","B","checked","mixed","neutral","verified","back","done"} /\ saved \in BOOLEAN
          /\ status \in {"unknown","exhausted","available"} /\ proof \in BOOLEAN
          /\ visible \in {"unknown","exhausted","available"}
SameView == visible = status
AccountScoped == IF phase \in {"A","back","done"} THEN ~saved /\ (phase = "done" \/ status = "exhausted")
                 ELSE saved
ProtectMixed == phase = "mixed" => status = "exhausted"
NeutralSibling == /\ (phase \in {"B","checked","neutral","verified"} => status /= "exhausted")
                  /\ (phase = "verified" => status = "available")
CompleteOnly == proof => phase \in {"checked","verified","done"}
Duplicate == /\ phase \in {"A","back"} /\ UNCHANGED <<phase,saved,status,proof>>
             /\ visible' = IF BrokenProjection THEN "unknown" ELSE status
Switch == /\ phase = "A" /\ phase' = "B" /\ saved' = TRUE
          /\ status' = "unknown" /\ visible' = status' /\ proof' = FALSE
CheckOther == /\ phase = "B" /\ phase' = "checked" /\ saved' = TRUE
              /\ status' = "available" /\ visible' = status' /\ proof' = TRUE
\* Account C's ordinary weekly zero must survive a partial inspect and
\* the subsequent forced retry. A disabled sibling must not strand B.
Mixed == /\ phase = "checked" /\ phase' = "mixed" /\ UNCHANGED saved
         /\ status' = IF BrokenMixed THEN "unknown" ELSE "exhausted"
         /\ visible' = status' /\ proof' = FALSE
RetryPartial == /\ phase = "mixed" /\ UNCHANGED vars
Neutral == /\ phase = "mixed" /\ phase' = "neutral" /\ UNCHANGED saved
           /\ status' = IF BrokenNeutral THEN status ELSE "unknown"
           /\ visible' = status' /\ proof' = FALSE
VerifyNeutral == /\ phase = "neutral" /\ phase' = "verified" /\ UNCHANGED saved
                 /\ status' = "available" /\ visible' = status' /\ proof' = TRUE
ReturnPartial == /\ phase \in {"B","checked","verified"} /\ phase' = "back" /\ saved' = FALSE
                 /\ status' = IF BrokenReturn THEN "available" ELSE "exhausted"
                 /\ visible' = status' /\ proof' = FALSE
RotateLogin == /\ phase = "back" /\ UNCHANGED <<phase,saved,status,visible>>
               /\ proof' = BrokenAuthorization
Recover == /\ phase = "back" /\ phase' = "done" /\ saved' = FALSE
           /\ status' = "available" /\ visible' = status' /\ proof' = TRUE
Next == Mixed \/ RetryPartial \/ Neutral \/ VerifyNeutral
        \/ Switch \/ CheckOther \/ Duplicate \/ ReturnPartial \/ RotateLogin \/ Recover
        \/ (phase = "done" /\ UNCHANGED vars)
Spec == Init /\ [][Next]_vars
LiveSpec == Spec /\ WF_vars(Switch) /\ WF_vars(ReturnPartial) /\ WF_vars(Recover)
            /\ WF_vars(Neutral) /\ WF_vars(VerifyNeutral)
EventuallyRecovered == (phase = "A") ~> (phase = "done")
====
