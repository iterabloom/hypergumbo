pub fn alpha(x: i32) i32 {
    if (x > 10) {
        return 1;
    } else {
        return 2;
    }
}

pub fn beta(y: i32) i32 {
    if (y > 20) {
        return 3;
    } else {
        return 4;
    }
}

pub fn gamma(z: i32) i32 {
    var n = z;
    while (n > 0) {
        n -= 1;
    }
    return n;
}
