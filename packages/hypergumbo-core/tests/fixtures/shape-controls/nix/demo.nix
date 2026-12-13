{
  alpha = x: if x > 10 then 1 else 2;
  beta = y: if y > 20 then 3 else 4;
  gamma = z: builtins.length [ z z ];
}
