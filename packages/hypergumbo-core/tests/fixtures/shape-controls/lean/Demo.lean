def alpha (x : Nat) : Nat :=
  if x > 10 then
    1
  else
    2

def beta (y : Nat) : Nat :=
  if y > 20 then
    3
  else
    4

def gamma (z : Nat) : Nat :=
  match z with
  | 0 => 0
  | n + 1 => gamma n
