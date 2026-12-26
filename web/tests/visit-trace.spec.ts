import {test,expect} from "@playwright/test";
test("recorded booking walkthrough follows the evidence",async({page})=>{
  await page.goto("/");
  const room=page.getByRole("region",{name:"Booking walkthrough"});
  await expect(room).toContainText("No tool call recorded");
  await room.getByRole("button",{name:"Next turn →"}).click();
  await expect(room).toContainText("check_availability");
  await room.getByRole("button",{name:/4 confirmation/i}).click();
  await expect(room).toContainText("book_slot");
  await page.setViewportSize({width:390,height:850});
  await room.getByRole("button",{name:"Privacy check"}).click();
  await expect(room).toContainText("Turn 1 of 1");
  await expect(room).not.toContainText("book_slot");
});
