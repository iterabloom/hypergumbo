__device__ int alpha(int x) {
    if (x > 10) {
        return 1;
    } else {
        return 2;
    }
}

__device__ int beta(int y) {
    if (y > 20) {
        return 3;
    } else {
        return 4;
    }
}

__device__ int gamma(int z) {
    while (z > 0) {
        z--;
    }
    return z;
}
