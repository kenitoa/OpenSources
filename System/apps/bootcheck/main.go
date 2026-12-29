package main

import (
	"flag"
	"fmt"
	"os"

	"dotger.local/os/internal/bootguard"
)

func main() {
	policy := flag.String("policy", "", "Required absolute root-owned policy file")
	flag.Parse()
	if *policy == "" {
		fmt.Fprintln(os.Stderr, "BOOT_POLICY_REQUIRED")
		os.Exit(1)
	}
	if err := bootguard.CheckFile(*policy); err != nil {
		fmt.Fprintln(os.Stderr, err.Error())
		os.Exit(1)
	}
	fmt.Println("NORMAL_RUNTIME")
}
