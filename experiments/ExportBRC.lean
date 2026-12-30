import BRC
open BRC

def indexOf (xs : List Flags) (x : Flags) : Nat := xs.idxOf x

def main : IO Unit := do
  let ds := declarations
  let output ← IO.getStdout
  for (lhs, i) in ds.zipIdx do
    output.putStrLn s!"\{\"lhs\":{i},\"minimum\":{indexOf ds (minimum lhs)}}"
    for (rhs, j) in ds.zipIdx do
      let w := counterexample lhs rhs
      let witness := match w with
        | none => "null"
        | some pairs => "[" ++ String.intercalate "," (pairs.map fun (edge : Fin 4 × Fin 4) => s!"[{edge.1.val},{edge.2.val}]") ++ "]"
      output.putStrLn s!"\{\"lhs\":{i},\"rhs\":{j},\"valid\":{check lhs rhs},\"witness\":{witness}}"
