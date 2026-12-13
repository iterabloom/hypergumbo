module Demo exposing (alpha, beta, gamma)


alpha : Int -> Int
alpha x =
    if x > 10 then
        1

    else
        2


beta : Int -> Int
beta y =
    if y > 20 then
        3

    else
        4


gamma : Int -> Int
gamma z =
    case z of
        1 ->
            2

        _ ->
            3
