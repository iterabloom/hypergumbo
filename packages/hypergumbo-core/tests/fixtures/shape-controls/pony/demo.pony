class Demo
  fun alpha(x: I32): I32 =>
    if x > 10 then
      1
    else
      2
    end

  fun beta(y: I32): I32 =>
    if y > 20 then
      3
    else
      4
    end

  fun gamma(z: I32): I32 =>
    var n = z
    while n > 0 do
      n = n - 1
    end
    n
