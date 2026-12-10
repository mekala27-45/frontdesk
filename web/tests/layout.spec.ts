import { expect, test } from "@playwright/test";

// The narrowest viewport of each layout: 320 px is the narrowest phone in
// common use, the others sit one pixel above the breakpoints in
// app/evidence.css, where the columns of the wider layout are tightest.
const WIDTHS = [320, 621, 901, 1201];

for (const width of WIDTHS) {
  test.describe(`at ${width} px`, () => {
    test.use({ viewport: { width, height: 900 } });

    for (const path of ["/", "/evidence/"]) {
      test(`${path} does not scroll sideways`, async ({ page }) => {
        const response = await page.goto(path);
        expect(response?.status()).toBe(200);
        await expect(page.locator("h1")).toBeVisible();
        const layout = await page.evaluate(() => {
          const root = document.documentElement;
          const past = Array.from(document.querySelectorAll("body *"))
            .filter(
              (element) =>
                element.getBoundingClientRect().right > root.clientWidth + 0.5,
            )
            .map((element) => {
              const parent = element.parentElement?.getAttribute("class") ?? "";
              return `.${parent} > ${element.tagName.toLowerCase()}`;
            });
          return {
            scrollWidth: root.scrollWidth,
            clientWidth: root.clientWidth,
            past: Array.from(new Set(past)),
          };
        });
        expect(
          layout.scrollWidth,
          `elements past the right edge: ${layout.past.join(", ")}`,
        ).toBe(layout.clientWidth);
      });
    }

    test("the claim squares are square and inside their grid", async ({
      page,
    }) => {
      await page.goto("/");
      const squares = await page
        .locator(".portfolio-claims")
        .evaluate((grid) => {
          const edge = grid.getBoundingClientRect().right;
          const boxes = Array.from(grid.children, (cell) =>
            cell.getBoundingClientRect(),
          );
          return {
            total: boxes.length,
            outside: boxes.filter((box) => box.right > edge + 0.5).length,
            stretched: boxes.filter(
              (box) => Math.abs(box.width - box.height) > 0.5,
            ).length,
          };
        });
      expect(squares.total).toBeGreaterThan(0);
      expect(squares).toMatchObject({ outside: 0, stretched: 0 });
    });
  });
}
