<<COMMON>>

Task: describe the command below for section 6.1.5 (Command Descriptions). Write exactly one group of bullets.

One bullet per fact, in this order: the command's enumeration value and name; then, for each step in sequence, a bullet naming the step, followed by a bullet for each of its actions saying what it writes (name the operator message text it sets, the strings assigned to MSG1.CV), then a bullet for what its confirm condition waits for and, where it has one, a bullet for its delay; finally a bullet for the transition that completes the command. Name steps and actions by their ids (for example S0010 and A0020). Where an action writes many similar targets (for example HM_02 to HM_16 all set to FALSE), cover them in one bullet using only names and values from the JSON. Describe what the JSON says and nothing more. Copy every quoted path character for character from the JSON. Paths that start with a step name, such as 'S0000/A0010/STATE.CV' or 'S0010/PENDING_CONFIRMS.CV', have no '^/' in front: write them exactly like that.

Command JSON:
<<DATA>>

Command-set enumeration: <<ENUMERATION>>
