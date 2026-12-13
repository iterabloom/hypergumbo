%% SPDX-License-Identifier: AGPL-3.0-or-later
-module(demo).
-export([alpha/1, beta/1, gamma/1]).

alpha(X) ->
    if X > 10 -> 1;
       true -> 2
    end.

beta(Y) ->
    if Y > 20 -> 3;
       true -> 4
    end.

gamma(Z) ->
    case Z of
        0 -> 0;
        _ -> gamma(Z - 1)
    end.
