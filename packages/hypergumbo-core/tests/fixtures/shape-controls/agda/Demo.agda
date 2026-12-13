module Demo where

data Nat : Set where
  zero : Nat
  suc : Nat -> Nat

alpha : Nat -> Nat
alpha zero = suc zero
alpha (suc n) = n

beta : Nat -> Nat
beta zero = suc zero
beta (suc m) = m

gamma : Nat -> Nat
gamma n = suc (suc n)
