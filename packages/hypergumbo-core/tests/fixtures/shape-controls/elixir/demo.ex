# SPDX-License-Identifier: AGPL-3.0-or-later
defmodule Demo do
  def alpha(x) do
    if x > 10 do
      1
    else
      2
    end
  end

  def beta(y) do
    if y > 20 do
      3
    else
      4
    end
  end

  def gamma(z) do
    Enum.reduce(1..z, 0, fn n, acc -> acc + n end)
  end
end
