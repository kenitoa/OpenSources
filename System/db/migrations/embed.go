package migrations

import "embed"

// Files contains immutable, numbered forward migrations.
//
//go:embed *.sql
var Files embed.FS
