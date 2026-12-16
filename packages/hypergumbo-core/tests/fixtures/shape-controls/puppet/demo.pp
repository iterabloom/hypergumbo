class alpha ($x = 1) {
  if $x > 10 {
    notice('1')
  } else {
    notice('2')
  }
}

class beta ($y = 1) {
  if $y > 20 {
    notice('3')
  } else {
    notice('4')
  }
}

class gamma ($z = 1) {
  package { 'nginx':
    ensure => present,
  }
}
