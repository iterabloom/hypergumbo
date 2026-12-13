;; SPDX-License-Identifier: AGPL-3.0-or-later
(defun alpha (x)
  (if (> x 10)
      1
      2))

(defun beta (y)
  (if (> y 20)
      3
      4))

(defun gamma (z)
  (loop while (> z 0)
        do (setf z (- z 1)))
  z)
