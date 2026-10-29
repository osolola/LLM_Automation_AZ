<<COMMON>>

Task: for section 6.1.6 (Failure and Alarm Behavior), Part A, describe the failure logic below. Write one group of bullets.

The branches are listed in evaluation order. State explicitly that the checks are made in that order, that evaluation stops at the first matching condition, and that a later check is only reached when every earlier condition was false. Then describe each branch in order: its condition, the value it assigns to FAIL, and the failure text it writes. Some branches sit inside the ELSE part of earlier checks or inside another condition (see `reached_via`): say so when it applies, in particular where a branch is only reached when a further condition holds. Do not describe the branches as independent conditions.

Fail-logic branches JSON:
<<DATA>>
