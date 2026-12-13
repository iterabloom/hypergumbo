function r = alpha(x)
    if x > 10
        r = 1;
    else
        r = 2;
    end
end

function r = beta(y)
    if y > 20
        r = 3;
    else
        r = 4;
    end
end

function r = gamma(z)
    r = z;
    while r > 0
        r = r - 1;
    end
end
