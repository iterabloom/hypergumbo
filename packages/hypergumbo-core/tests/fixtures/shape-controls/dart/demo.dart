// SPDX-License-Identifier: AGPL-3.0-or-later
int alpha(int x) {
  if (x > 10) {
    return 1;
  } else {
    return 2;
  }
}

int beta(int y) {
  if (y > 20) {
    return 3;
  } else {
    return 4;
  }
}

int gamma(int z) {
  while (z > 0) {
    z--;
  }
  return z;
}
