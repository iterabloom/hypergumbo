module Demo

let alpha x =
    if x > 10 then
        1
    else
        2

let beta y =
    if y > 20 then
        3
    else
        4

let gamma z =
    match z with
    | 1 -> 2
    | _ -> 3
