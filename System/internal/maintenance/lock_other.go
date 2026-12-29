//go:build !linux

package maintenance

func acquire(_ string, _ bool) (func(), error) { return nil, ErrActive }
