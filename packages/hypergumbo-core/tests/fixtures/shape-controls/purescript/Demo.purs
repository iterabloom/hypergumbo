module Demo where

import Prelude

-- alpha and beta share one skeleton over BOTH equations; gamma has alpha's
-- signature and first equation and a different second one, so a shape read
-- from the first equation alone would put it with them.

alpha :: Int -> Int
alpha 0 = 0
alpha x =
  if x > 10
    then 1
    else 2

beta :: Int -> Int
beta 0 = 5
beta y =
  if y > 20
    then 3
    else 4

gamma :: Int -> Int
gamma 0 = 0
gamma z = case z of
  1 -> 2
  _ -> 3
