module demo
contains
  integer function alpha(x)
    integer, intent(in) :: x
    if (x > 10) then
      alpha = 1
    else
      alpha = 2
    end if
  end function alpha

  integer function beta(y)
    integer, intent(in) :: y
    if (y > 20) then
      beta = 3
    else
      beta = 4
    end if
  end function beta

  integer function gamma(z)
    integer, intent(in) :: z
    gamma = z
    do while (gamma > 0)
      gamma = gamma - 1
    end do
  end function gamma
end module demo
