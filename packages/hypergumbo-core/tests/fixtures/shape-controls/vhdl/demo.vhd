package demo is
end package demo;

package body demo is
  function alpha(x : integer) return integer is
  begin
    if x > 10 then
      return 1;
    else
      return 2;
    end if;
  end function alpha;

  function beta(y : integer) return integer is
  begin
    if y > 20 then
      return 3;
    else
      return 4;
    end if;
  end function beta;

  function gamma(z : integer) return integer is
    variable n : integer := z;
  begin
    while n > 0 loop
      n := n - 1;
    end loop;
    return n;
  end function gamma;
end package body demo;
