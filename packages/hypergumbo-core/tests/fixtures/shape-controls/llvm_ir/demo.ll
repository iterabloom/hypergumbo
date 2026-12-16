define i32 @alpha(i32 %x) {
entry:
  %c = icmp sgt i32 %x, 10
  br i1 %c, label %a, label %b
a:
  ret i32 1
b:
  ret i32 2
}

define i32 @beta(i32 %y) {
entry:
  %c = icmp sgt i32 %y, 20
  br i1 %c, label %a, label %b
a:
  ret i32 3
b:
  ret i32 4
}

define i32 @gamma(i32 %z) {
entry:
  %d = sub i32 %z, 1
  %e = mul i32 %d, %z
  ret i32 %e
}
