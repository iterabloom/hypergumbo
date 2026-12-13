alpha[x_] := If[x > 10, 1, 2]

beta[y_] := If[y > 20, 3, 4]

gamma[z_] := Module[{t = z}, While[t > 0, t--]; t]
