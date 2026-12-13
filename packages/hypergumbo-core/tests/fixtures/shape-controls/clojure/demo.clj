;; SPDX-License-Identifier: AGPL-3.0-or-later
(ns demo)

(defn alpha [x]
  (if (> x 10)
    1
    2))

(defn beta [y]
  (if (> y 20)
    3
    4))

(defn gamma [z]
  (loop [n z]
    (when (pos? n)
      (recur (dec n)))))
