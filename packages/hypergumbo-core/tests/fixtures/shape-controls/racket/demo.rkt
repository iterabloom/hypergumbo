#lang racket
;; SPDX-License-Identifier: AGPL-3.0-or-later
(define (alpha x)
  (if (> x 10)
      1
      2))

(define (beta y)
  (if (> y 20)
      3
      4))

(define (gamma z)
  (let loop ([n z])
    (when (> n 0)
      (loop (- n 1)))))
