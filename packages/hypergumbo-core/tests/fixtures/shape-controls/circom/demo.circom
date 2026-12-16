pragma circom 2.0.0;

function alpha(x) {
    if (x > 10) {
        return 1;
    } else {
        return 2;
    }
}

function beta(y) {
    if (y > 20) {
        return 3;
    } else {
        return 4;
    }
}

function gamma(z) {
    var n = z;
    while (n > 0) {
        n = n - 1;
    }
    return n;
}
