package demo

func Alpha(x int) int {
	if x > 10 {
		return 1
	} else {
		return 2
	}
}

func Beta(y int) int {
	if y > 20 {
		return 3
	} else {
		return 4
	}
}

func Gamma(z int) int {
	for z > 0 {
		z--
	}
	return z
}
