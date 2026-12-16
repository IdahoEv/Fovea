# Add a grid neighbor counter

Count live neighbors of a cell in a boolean grid.

## Acceptance criteria
- `smoke/grid_{run}.py` defines `count_neighbors(grid: list[list[bool]], row: int, col: int) -> int`.
- Counts the up to eight surrounding cells; the cell itself is not counted.
- Positions outside the grid are ignored.
- An out-of-range `row` or `col` raises `IndexError`.
- `tests/test_grid_{run}.py` (pytest) checks that the center cell of a 3x3 all-true grid has 8 neighbors.
